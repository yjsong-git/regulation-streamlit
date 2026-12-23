"""Question interface for the regulation search service."""
from datetime import date, datetime
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from fastapi import HTTPException
import streamlit as st

from regulation_agent.app import Question, approve, ask, document_inventory, register
from regulation_agent.register_catalog import read_catalog


@st.cache_resource
def bundled_database():
    directory = TemporaryDirectory(prefix="regulation-app-")
    path = str(Path(directory.name) / "regulations.sqlite3")
    catalog = Path(__file__).resolve().parent / "regulations" / "catalog.json"
    manifests = read_catalog(catalog)
    os.environ["REGULATION_DB"] = path
    for manifest in manifests:
        register(manifest)
        doc = manifest["document"]
        if doc["effective_date"]:
            approve(doc["doc_id"], doc["version_id"], date.fromisoformat(doc["effective_date"]))
    return directory, path


TITLE = "해외사무소 총무(운영 업무) 지원 에이전트"
st.set_page_config(page_title=TITLE, page_icon="🔎")
st.title(TITLE)

# An existing deployment database takes precedence over the bundled sources.
configured_db = os.getenv("INTERNAL_REGULATION_DB")
if configured_db:
    if not Path(configured_db).is_file():
        st.error("규정 데이터베이스를 찾을 수 없습니다.")
        st.stop()
    os.environ["REGULATION_DB"] = configured_db
else:
    _, database_path = bundled_database()
    os.environ["REGULATION_DB"] = database_path
    st.caption("시행일이 확인된 규정을 기준일에 맞춰 검색합니다.")

missing = [name for name in ("GROQ_API_KEY", "GROQ_MODEL") if not os.getenv(name, "").strip()]
if os.getenv("ALLOW_INTERNAL_GROQ", "").strip() != "1":
    missing.append('ALLOW_INTERNAL_GROQ = "1"')
groq_enabled = not missing
inventory_panel = st.container()
with st.expander("Groq 답변 생성 도움말"):
    st.write("Groq 답변을 선택하면 질문과 검색된 규정 발췌문이 Groq에 전송됩니다.")
    if missing:
        st.write("Streamlit 앱 관리자의 Settings → Secrets에 다음 설정이 필요합니다.")
        st.code("\n".join(missing), language=None)
    else:
        st.caption(f"설정된 모델 {os.environ['GROQ_MODEL']}")

with st.form("question-form"):
    question = st.text_area("규정 질문", max_chars=1000)
    as_of = st.date_input("기준일", value=datetime.now(ZoneInfo("Asia/Seoul")).date())
    use_groq = st.checkbox("Groq으로 답변 생성", value=groq_enabled, disabled=not groq_enabled)
    if missing:
        st.caption("Groq 사용에 필요한 설정 · " + ", ".join(missing))
    submitted = st.form_submit_button("답변 보기", type="primary")

with inventory_panel.expander("참고 규정 및 시행일", expanded=True):
    st.caption(f"조회 기준일 {as_of.isoformat()}")
    st.dataframe(document_inventory(as_of), hide_index=True)

if submitted:
    if len(question.strip()) < 2:
        st.warning("질문을 두 글자 이상 입력하세요.")
    else:
        with st.spinner("규정 근거를 확인하고 있습니다."):
            request = Question(question=question, as_of=as_of,
                               mode="groq" if use_groq and groq_enabled else "search")
            try:
                result = ask(request)
            except HTTPException as exc:
                st.warning(f"{exc.detail} 아래에서 검색된 원문을 확인할 수 있습니다.")
                result = ask(Question(question=question, as_of=as_of))

        st.subheader("답변")
        if result.get("model"):
            st.caption(f"Groq 응답 모델 · {result['model']}")
        elif result.get("requested_model"):
            st.caption(f"Groq 요청 모델 · {result['requested_model']} (응답 모델 ID 미제공)")
        if result["answer"]:
            st.text(result["answer"])
        else:
            source = result["sources"][0]
            st.caption("검색 순위가 가장 높은 규정의 원문 발췌")
            st.text(source["excerpt"])
            if source["excerpt_truncated"]:
                st.caption("조건과 예외는 아래 근거 규정에서 원문을 확인하세요.")
        if result["sources"]:
            st.subheader("근거 규정")
        for source in result["sources"]:
            label = " · ".join(filter(None, [source["title"], source["article_no"], source.get("paragraph")]))
            with st.expander(label):
                st.caption(f"시행일 {source['effective_date']}")
                if source["page_start"]:
                    st.caption(f"PDF {source['page_start']}–{source['page_end']}페이지")
                st.text(source["excerpt"])
                if source["excerpt_truncated"]:
                    st.caption("이 발췌문은 원문 일부입니다.")
