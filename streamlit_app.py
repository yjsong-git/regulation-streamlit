"""Question interface for the regulation search service."""
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from math import ceil
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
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


@st.cache_resource
def groq_cooldown():
    return {"until": 0.0}


def retry_delay(value):
    if value:
        if value.isascii() and value.isdecimal() and len(value) <= 10:
            return max(1, int(value))
        try:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo:
                return max(1, ceil((retry_at - datetime.now(timezone.utc)).total_seconds()))
        except (ValueError, OverflowError):
            pass
    return 60


@st.dialog("Groq 사용 한도에 도달했습니다")
def show_quota_dialog():
    st.write("현재 새 질문을 받을 수 없습니다. 사용 한도가 회복된 뒤 다시 시도해 주세요.")
    if st.button("확인", key="quota-dialog-confirm"):
        st.rerun()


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
quota = groq_cooldown()
remaining = max(0, ceil(quota["until"] - monotonic()))
if remaining:
    st.warning(f"Groq 사용 한도에 도달해 질문을 잠시 중단했습니다. 약 {remaining:,}초 후 다시 확인하세요.")
    st.button("한도 상태 다시 확인")
if st.session_state.pop("show_quota_dialog", False):
    show_quota_dialog()
with st.form("question-form"):
    question = st.text_area("규정 질문", max_chars=1000, disabled=bool(remaining))
    as_of = st.date_input("기준일", value=datetime.now(ZoneInfo("Asia/Seoul")).date())
    use_groq = st.checkbox("Groq으로 답변 생성", value=groq_enabled, disabled=not groq_enabled)
    if missing:
        st.caption("Groq 사용에 필요한 설정 · " + ", ".join(missing))
    submitted = st.form_submit_button("답변 보기", type="primary", disabled=bool(remaining))

with inventory_panel.expander("참고 규정 및 시행일", expanded=True):
    st.caption(f"조회 기준일 {as_of.isoformat()}")
    st.dataframe(document_inventory(as_of), hide_index=True)

if submitted:
    if quota["until"] > monotonic():
        st.session_state["show_quota_dialog"] = True
        st.rerun()
    if len(question.strip()) < 2:
        st.warning("질문을 두 글자 이상 입력하세요.")
    else:
        with st.spinner("규정 근거를 확인하고 있습니다."):
            request = Question(question=question, as_of=as_of,
                               mode="groq" if use_groq and groq_enabled else "search")
            try:
                result = ask(request)
            except HTTPException as exc:
                if exc.status_code == 429:
                    delay = retry_delay((exc.headers or {}).get("Retry-After"))
                    quota["until"] = max(quota["until"], monotonic() + delay)
                    st.session_state["show_quota_dialog"] = True
                    st.rerun()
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


st.divider()
st.caption("질문에 대한 답변은 Groq의 무료 플랜 내에서 오픈웨이트 모델(Qwen)의 한도 내에서 제공합니다.")
if missing:
    st.caption("앱 관리자 설정의 Secrets에서 다음 항목을 확인하세요. " + ", ".join(missing))
else:
    st.caption(f"설정된 모델 {os.environ['GROQ_MODEL']}")
