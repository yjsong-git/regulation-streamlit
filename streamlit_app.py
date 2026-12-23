"""Question interface for the regulation search service."""
from datetime import date, datetime
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from fastapi import HTTPException
import streamlit as st

from regulation_agent.app import Question, approve, ask, register


@st.cache_resource
def demo_database():
    directory = TemporaryDirectory(prefix="regulation-demo-")
    os.environ["REGULATION_DB"] = str(Path(directory.name) / "demo.sqlite3")
    content = "제1조(출장 신청) 출장자는 출발 7일 전까지 출장 신청서를 제출한다."
    document = {
        "doc_id": "demo-travel", "version_id": "demo-v1", "title": "모의 출장 규정",
        "revision_date": "2025-01-01", "effective_date": "2025-01-01",
        "source_file": "모의 출장 규정",
    }
    register({"document": document, "chunks": [{
        "chunk_id": "demo-travel/demo-v1/제1조", "content": content,
        "metadata": {"article_no": "제1조", "heading": "출장 신청"},
        "blocks": [{"source": {"paragraph": 1}}],
    }]})
    approve("demo-travel", "demo-v1", date(2025, 1, 1))
    return directory


st.set_page_config(page_title="해외사무소 규정 검색", page_icon="🔎")
st.title("해외사무소 규정 검색")

# Demo mode is the default for hosting. Set an existing database path for internal use.
configured_db = os.getenv("INTERNAL_REGULATION_DB")
if configured_db:
    if not Path(configured_db).is_file():
        st.error("규정 데이터베이스를 찾을 수 없습니다.")
        st.stop()
    os.environ["REGULATION_DB"] = configured_db
else:
    demo_database()
    st.info("모의 출장 규정으로 검색할 수 있습니다. 예시 질문은 ‘출장 신청은 언제까지 해야 하나요?’입니다.")

groq_ready = bool(os.getenv("GROQ_API_KEY") and os.getenv("GROQ_MODEL"))
groq_enabled = groq_ready and (not configured_db or os.getenv("ALLOW_INTERNAL_GROQ") == "1")
with st.form("question-form"):
    question = st.text_area("규정 질문", max_chars=1000)
    as_of = st.date_input("기준일", value=datetime.now(ZoneInfo("Asia/Seoul")).date())
    use_groq = st.checkbox("Groq으로 근거 요약", disabled=not groq_enabled,
                          help="켜면 질문과 검색된 발췌문을 Groq에 전송합니다.")
    submitted = st.form_submit_button("검색", type="primary")

if submitted:
    if len(question.strip()) < 2:
        st.warning("질문을 두 글자 이상 입력하세요.")
    else:
        try:
            with st.spinner("규정 근거를 찾고 있습니다."):
                result = ask(Question(question=question, as_of=as_of,
                                      mode="groq" if use_groq and groq_enabled else "search"))
        except HTTPException as exc:
            st.error(exc.detail)
        else:
            if result["answer"]:
                st.subheader("답변")
                st.text(result["answer"])
            if result["sources"]:
                st.subheader("근거 규정")
            for source in result["sources"]:
                label = " · ".join(filter(None, [source["title"], source["article_no"]]))
                with st.expander(label):
                    st.caption(f"시행일 {source['effective_date']}")
                    if source["page_start"]:
                        st.caption(f"PDF {source['page_start']}–{source['page_end']}페이지")
                    st.text(source["excerpt"])
                    if source["excerpt_truncated"]:
                        st.caption("이 발췌문은 원문 일부입니다.")
