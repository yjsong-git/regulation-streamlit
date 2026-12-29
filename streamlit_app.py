"""Question interface for the regulation search service."""
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from hmac import compare_digest
from html import escape
import json
from math import ceil
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4
from zoneinfo import ZoneInfo
from zipfile import BadZipFile
from xml.etree.ElementTree import ParseError

from defusedxml.common import DefusedXmlException

from fastapi import HTTPException
import streamlit as st

from regulation_agent.app import STOP, Question, approve, ask, compact, document_inventory, register, use_database
from regulation_agent.groq_usage import latest_groq_failure, latest_groq_usage
from regulation_agent.feedback import NEGATIVE_REASONS, FeedbackStorageError, feedback_report, save_feedback
from regulation_agent.register_catalog import read_catalog
from regulation_agent.session_upload import MAX_SESSION_UPLOADS, SessionRegulations


@st.cache_resource
def bundled_database():
    directory = TemporaryDirectory(prefix="regulation-app-")
    path = str(Path(directory.name) / "regulations.sqlite3")
    catalog = Path(__file__).resolve().parent / "regulations" / "catalog.json"
    manifests = read_catalog(catalog)
    with use_database(path):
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


@st.dialog("Groq 사용 한도에 도달했습니다 (HTTP 429)")
def show_quota_dialog():
    st.write("현재 새 질문을 받을 수 없습니다. 사용 한도가 회복된 뒤 다시 시도해 주세요.")
    if st.button("확인", key="quota-dialog-confirm"):
        st.rerun()


def relevant_sentence(excerpt, question):
    """Return the original text span that best matches the question."""
    segments = re.split(r"((?<=[다요함됨]\.)[ \t]+|\n)", excerpt)
    terms = {
        re.sub(r"(?:에서|에게|의|은|는|이|가|을|를|에)$", "", word) if len(word) >= 3 else word
        for word in re.findall(r"[가-힣a-zA-Z0-9]+", question.lower()) if word not in STOP
    }
    terms = {word for word in terms if len(word) >= 2}
    scores = [sum(len(word) for word in terms if word in compact(segment)) for segment in segments]
    best = max(range(len(segments)), key=scores.__getitem__)
    selected = segments[best].strip()
    if not scores[best] or not selected:
        return None
    start = sum(map(len, segments[:best])) + len(segments[best]) - len(segments[best].lstrip())
    return start, start + len(selected)


def highlighted_excerpt(source, question):
    excerpt = source["excerpt"]
    faq_answer = source.get("reference_answer")
    if faq_answer and (start := excerpt.find(faq_answer)) >= 0:
        span = (start, start + len(faq_answer))
    else:
        span = (0, len(excerpt)) if source.get("paragraph") else relevant_sentence(excerpt, question)
    if span:
        start, end = span
        highlighted = (escape(excerpt[:start]) + f"<strong><u>{escape(excerpt[start:end])}</u></strong>"
                       + escape(excerpt[end:]))
    else:
        highlighted = escape(excerpt)
    return '<div style="white-space: pre-wrap; overflow-wrap: anywhere;">' + highlighted + '</div>'


def local_answer_preview(sources, question):
    previews = []
    for source in sources:
        if faq_answer := source.get("reference_answer"):
            previews.append(faq_answer)
            continue
        excerpt = source["excerpt"]
        span = relevant_sentence(excerpt, question)
        if not span:
            continue
        start, end = span
        selected = excerpt[start:end]
        # Keep the usual limit and its adjoining exception together when they form one rule.
        if source.get("paragraph"):
            exception = re.match(r"\s*((?:단\s*[,，]|다만\s*[,，])[^\n]+)", excerpt[end:])
            if exception:
                selected += "\n" + exception[1].strip()
        topic = source.get("staff_position_topic")
        previews.append(f"{topic}\n{selected}" if topic else selected)
    if not previews:
        return "검색된 조항이 있습니다. 질문에 직접 답하는 내용은 인용 원문에서 확인해 주세요."
    return "\n\n".join(previews)


TITLE = "해외사무소 총무(운영 업무) 지원 에이전트"
st.set_page_config(
    page_title="해외사무소 운영규정 검색",
    page_icon="📘",
    layout="wide",
)

st.markdown("""
<style>
    @import url('https://cdn.jsdelivr.net/gh/orioncactus/pretendard/dist/web/static/pretendard.css');

    #MainMenu, footer, header[data-testid="stHeader"],
    [data-testid="stDecoration"], [data-testid="stAppDeployButton"] {
        visibility: hidden;
    }

    [data-testid="stSidebarCollapsedControl"], [data-testid="stExpandSidebarButton"] {
        visibility: visible;
    }

    [data-testid="stSidebar"] { background: #f1f7f7; }
    [data-testid="stChatMessage"] {
        border: 1px solid #d9e7e8;
        border-radius: 14px;
        padding: 1rem;
    }

    .block-container {
        padding-top: 2rem;
        padding-bottom: 3rem;
        max-width: 1560px;
    }

    html, body, [data-testid="stAppViewContainer"], [class*="css"],
    .stTextArea textarea, .stTextInput input, .stButton button,
    .stFormSubmitButton button {
        font-family: 'Pretendard', -apple-system, BlinkMacSystemFont, sans-serif;
    }

    .stTextInput > div > div > input,
    .stTextArea textarea, .stChatInput > div {
        border-radius: 12px !important;
        border: 1px solid #CBD5E1 !important;
        box-shadow: 0 2px 6px rgba(15, 23, 42, 0.04);
    }

    .stButton button, .stFormSubmitButton button {
        border-radius: 12px;
    }

    .reg-card {
        background: #FFFFFF;
        border: 1px solid #E2E8F0;
        border-left: 4px solid #004B87;
        border-radius: 10px;
        padding: 16px 20px;
        margin-bottom: 12px;
        box-shadow: 0 1px 3px rgba(0, 0, 0, 0.03);
    }

    .reg-title {
        font-size: 1rem;
        font-weight: 700;
        color: #0F172A;
        margin-bottom: 6px;
    }

    .reg-meta {
        font-size: 0.8rem;
        color: #64748B;
        margin-bottom: 8px;
    }

    .reg-badge {
        display: inline-block;
        background: #E0F2FE;
        color: #0369A1;
        font-size: 0.75rem;
        font-weight: 600;
        padding: 2px 8px;
        border-radius: 999px;
        margin-right: 6px;
    }
</style>
""", unsafe_allow_html=True)
st.title(TITLE)
st.caption(
    "해외사무소 운영(예산집행 및 회계정산, 현지직원 운용, 공용차량 관리)에 관한 "
    "Q&A 에이전트 개념검증(PoC) 및 시범 테스트 중입니다. "
    "자연어로 질문하고, 규정에 근거한 답변을 받아보세요."
)

# An existing deployment database takes precedence over the bundled sources.
configured_db = os.getenv("INTERNAL_REGULATION_DB")
if configured_db:
    if not Path(configured_db).is_file():
        st.error("규정 데이터베이스를 찾을 수 없습니다.")
        st.stop()
    database_path = configured_db
else:
    _, database_path = bundled_database()

missing = [name for name in ("GROQ_API_KEY", "GROQ_MODEL") if not os.getenv(name, "").strip()]
if os.getenv("ALLOW_INTERNAL_GROQ", "").strip() != "1":
    missing.append('ALLOW_INTERNAL_GROQ = "1"')
groq_enabled = not missing
session_index = st.session_state.get("session_index")
search_path = session_index.path if session_index else database_path
today = datetime.now(ZoneInfo("Asia/Seoul")).date()

def render_groq_usage():
    st.subheader("Groq 잔여 한도")
    model = os.getenv("GROQ_MODEL", "").strip()
    failure = latest_groq_failure(model)
    if failure:
        st.caption("최근 Groq 오류")
        when = failure.received_at.astimezone(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%d %H:%M:%S KST")
        stage = "질문 분석" if failure.stage == "analysis" else "답변 생성"
        status = f"HTTP {failure.status}" if failure.status is not None else "HTTP 상태 없음"
        st.text(f"{when}\n{stage} · {model}\n{status} · {failure.code}")
    snapshot = latest_groq_usage(model)
    if not snapshot:
        st.caption("현재 앱에서 수신한 Groq 한도 정보가 없습니다. Groq 호출이 발생하면 표시됩니다.")
        return
    seoul = ZoneInfo("Asia/Seoul")
    timestamp = snapshot.received_at.astimezone(seoul).strftime("%Y-%m-%d %H:%M:%S")
    status = " · 최근 응답 429" if snapshot.status == 429 else ""
    st.caption(f"{model} · {timestamp} KST 기준{status}")
    limit = snapshot.requests
    remaining = f"{limit.remaining:,}" if limit.remaining is not None else "미제공"
    total = f" / {limit.total:,}" if limit.total is not None else ""
    st.text(f"일일 요청 잔여  {remaining}{total}")
    reset = (limit.resets_at.astimezone(seoul).strftime("%Y-%m-%d %H:%M:%S KST")
             if limit.resets_at else "미제공")
    st.caption(f"초기화 예정  {reset}")
    st.caption("최근 응답 기준이며 실시간 잔여량이나 과금 정보와 다를 수 있습니다.")


def render_public_groq_limits():
    snapshot = latest_groq_usage(os.getenv("GROQ_MODEL", "").strip())
    if not snapshot:
        st.caption("Groq 분당 토큰 · 일일 요청 잔여량 · 아직 수신한 정보 없음")
        return
    seoul = ZoneInfo("Asia/Seoul")
    now = datetime.now(timezone.utc)
    for label, limit in (("분당 토큰", snapshot.tokens), ("일일 요청", snapshot.requests)):
        remaining = f"{limit.remaining:,}" if limit.remaining is not None else "미제공"
        total = f" / {limit.total:,}" if limit.total is not None else ""
        if limit.resets_at:
            reset = limit.resets_at.astimezone(seoul).strftime("%Y-%m-%d %H:%M:%S KST")
            reset_label = "초기화 예정" if limit.resets_at > now else "최근 응답의 초기화 시각"
            reset_info = f"{reset_label} {reset}"
        else:
            reset_info = "초기화 시각 미제공"
        st.caption(f"Groq {label} 잔여량 {remaining}{total} · {reset_info}")
    observed = snapshot.received_at.astimezone(seoul).strftime("%Y-%m-%d %H:%M:%S KST")
    st.caption(f"최근 Groq 응답 기준 {observed}")


def clear_conversation():
    for key in ("conversation", "selected_sources", "saved_feedback_ids", "pending_feedback_id"):
        st.session_state.pop(key, None)


def render_answer(answer_id, question, result):
    excerpts = [] if result["answer"] else result["sources"][:1]
    if excerpts and excerpts[0].get("staff_position_topic"):
        excerpts = result["sources"]
    displayed = result["answer"] or local_answer_preview(excerpts, question)
    with st.chat_message("assistant"):
        model = result.get("model") or result.get("requested_model")
        st.caption(" · ".join(filter(None, [f"기준일 {result['as_of']}", model])))
        if not result["answer"]:
            st.caption("FAQ 답변 발췌" if excerpts and excerpts[0].get("reference_answer") else
                       "관련 문장 발췌 · 세부 조건은 인용 원문에서 확인하세요.")
        st.text(displayed)
        for number, source in enumerate(result["sources"], 1):
            if st.button(source["title"], key=f"citation-{answer_id}-{number}"):
                st.session_state.setdefault("selected_sources", {})[answer_id] = source
        st.caption("👎 평가를 제출하면 사유와 함께 질문·답변이 개선 검토용으로 저장됩니다.")
        saved = st.session_state.setdefault("saved_feedback_ids", set())
        if answer_id in saved:
            st.caption("평가를 저장했습니다.")
        else:
            up = st.button("👍 만족", key=f"up-{answer_id}")
            down = st.button("👎 불만족", key=f"down-{answer_id}")
            if down:
                st.session_state["pending_feedback_id"] = answer_id

            reasons = []
            submitted = False
            if st.session_state.get("pending_feedback_id") == answer_id and not up:
                with st.form(f"negative-feedback-{answer_id}"):
                    reasons = st.multiselect("불만족 사유 (복수 선택 가능)", list(NEGATIVE_REASONS),
                                             format_func=NEGATIVE_REASONS.__getitem__)
                    submitted = st.form_submit_button("불만족 평가 제출")
                    canceled = st.form_submit_button("취소")
                if canceled:
                    st.session_state.pop("pending_feedback_id", None)
                    st.rerun()
                if submitted and not reasons:
                    st.warning("불만족 사유를 하나 이상 선택해 주세요.")
            if up or (submitted and reasons):
                try:
                    save_feedback(answer_id, "up" if up else "down", question, displayed, result,
                                  reasons=reasons)
                except FeedbackStorageError:
                    st.error("평가를 저장할 수 없습니다. 잠시 뒤 다시 시도해 주세요.")
                else:
                    saved.add(answer_id)
                    if st.session_state.get("pending_feedback_id") == answer_id:
                        st.session_state.pop("pending_feedback_id", None)
                    st.rerun()



usage_panel = None
with st.sidebar:
    st.subheader("업무 메뉴")
    st.button("＋ 새 질문", type="primary", on_click=clear_conversation)
    as_of = st.date_input("기준일", value=today)
    use_groq = st.checkbox("Groq으로 답변 생성", value=groq_enabled and not session_index,
                           disabled=not groq_enabled,
                           key="groq-with-upload" if session_index else "groq-bundled")
    if session_index:
        st.caption("세션 업로드 규정이 적용됩니다. Groq을 선택하면 질문과 검색된 발췌문이 외부로 전송됩니다.")
    if missing:
        st.caption("Groq 사용에 필요한 설정 · " + ", ".join(missing))

    with st.expander("참고 규정 및 시행일", expanded=False):
        st.caption(f"조회 기준일 {as_of.isoformat()} · 검토 대기 문서는 검색과 답변에 사용하지 않습니다.")
        with use_database(search_path):
            inventory = document_inventory(as_of, include_ids=True)
        titles = {row["doc_id"]: row["문서명"] for row in inventory}
        for row in inventory:
            st.text(f"{row['문서명']}\n{row['시행일']} · {row['상태']}")
            if row["날짜 확인 근거"]:
                st.caption(row["날짜 확인 근거"])

    with st.expander("최신 규정 업로드"):
        st.caption("이 세션에서만 적용됩니다. 한글 문서는 HWPX로 저장해 올려주세요. 스캔 PDF는 미리 OCR이 필요합니다.")
        if message := st.session_state.pop("upload_message", None):
            st.success(message[0])
            for warning in message[1]:
                st.warning(warning)
        upload_count = session_index.count if session_index else 0
        with st.form("upload-regulation", clear_on_submit=True):
            uploaded = st.file_uploader("규정 파일 · 최대 10MB", type=["hwpx", "pdf"])
            replacement = st.selectbox("적용 방식", [None, *titles],
                                       format_func=lambda key: f"개정본 · {titles[key]}" if key else "새 문서 추가")
            kind = st.radio("문서 종류", ["regulation", "manual"], horizontal=True,
                            format_func=lambda value: "규정·지침" if value == "regulation" else "매뉴얼")
            revision = st.date_input("개정일 (비워 두면 파일명에서 확인)", value=None, min_value=date(1900, 1, 1),
                                      max_value=date(2100, 12, 31))
            add_document = st.form_submit_button("세션에 등록", disabled=upload_count >= MAX_SESSION_UPLOADS)
        st.caption(f"이 세션에 등록한 문서 {upload_count}/{MAX_SESSION_UPLOADS}")
        if session_index and st.button("세션 업로드 모두 지우기"):
            st.session_state.pop("session_index").close()
            st.session_state.pop("groq-with-upload", None)
            clear_conversation()
            st.rerun()
        if add_document:
            if not uploaded:
                st.warning("규정 파일을 선택하세요.")
            else:
                index = session_index or SessionRegulations(database_path)
                try:
                    with st.spinner("문서를 전처리하고 있습니다."):
                        title, count, warnings = index.add(
                            uploaded.name, uploaded.getbuffer(), revision, kind, replacement)
                except (ValueError, OSError, RuntimeError, BadZipFile, ParseError, DefusedXmlException) as exc:
                    if not session_index:
                        index.close()
                    st.error(f"등록하지 못했습니다. {exc}")
                else:
                    st.session_state["session_index"] = index
                    clear_conversation()
                    st.session_state["upload_message"] = (f"{title} · {count}개 청크 등록", warnings)
                    st.rerun()


    if admin_password := os.getenv("FEEDBACK_ADMIN_PASSWORD"):
        with st.expander("답변 평가 관리"):
            password = st.text_input("관리자 비밀번호", type="password", key="feedback-admin-password")
            if password and compare_digest(password.encode(), admin_password.encode()):
                usage_panel = st.container()
                st.button("최근 한도 정보 다시 표시")
                try:
                    report = feedback_report()
                except FeedbackStorageError as exc:
                    st.error(str(exc))
                else:
                    st.write(f"만족 {report['counts']['up']}건 · 불만족 {report['counts']['down']}건")
                    if any(report["negative_reason_counts"].values()):
                        st.caption("불만족 사유별 건수 · 복수 선택 포함")
                        for label, count in report["negative_reason_counts"].items():
                            if count:
                                st.text(f"{label}  {count}건")
                    st.download_button("불만족 평가 및 집계 다운로드",
                                       data=json.dumps(report, ensure_ascii=False, indent=2),
                                       file_name="regulation-feedback.json", mime="application/json")
            elif password:
                st.error("관리자 비밀번호를 확인하세요.")

quota = groq_cooldown()
remaining = max(0, ceil(quota["until"] - monotonic()))
if st.session_state.pop("show_quota_dialog", False):
    show_quota_dialog()

conversation = st.session_state.setdefault("conversation", [])
st.subheader("질문과 답변")
thread = st.container()
if remaining:
    st.warning(f"Groq 사용 한도에 도달했습니다. 약 {remaining:,}초 후 다시 확인하세요.")
    st.button("한도 상태 다시 확인")
public_groq_limits = st.container()
question = st.chat_input("해외사무소 운영 규정을 질문하세요", max_chars=1000,
                         disabled=bool(remaining))
if question:
    if quota["until"] > monotonic():
        st.session_state["show_quota_dialog"] = True
        st.rerun()
    if len(question.strip()) < 2:
        st.warning("질문을 두 글자 이상 입력하세요.")
    else:
        with st.spinner("규정 근거를 확인하고 있습니다."), use_database(search_path):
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
                st.warning(f"{exc.detail} 검색된 원문을 표시합니다.")
                result = ask(Question(question=question, as_of=as_of))
        conversation.append((uuid4().hex, question, result))

with thread:
    if not conversation:
        st.info("예시 질문: 사무소에 현금을 얼마까지 보관할 수 있나요?")
    selected_sources = st.session_state.setdefault("selected_sources", {})
    for answer_id, question_text, response in conversation:
        chat, evidence = st.columns([55, 45], gap="medium")
        with chat:
            with st.chat_message("user"):
                st.text(question_text)
            render_answer(answer_id, question_text, response)
        with evidence:
            if response["sources"]:
                st.subheader("인용 원문")
                source = selected_sources.get(answer_id, response["sources"][0])
                with st.container(border=True):
                    st.markdown("**" + source["title"].replace("*", "\\*") + "**")
                    locator = " ".join(filter(None, [source["article_no"], source.get("paragraph")]))
                    if locator:
                        st.caption(f"조항 · {locator}")
                    elif source.get("reference_citations"):
                        st.caption("FAQ에 기재된 관련 규정")
                        st.text(source["reference_citations"])
                    st.caption(f"시행일 {source['effective_date']}")
                    if start := source.get("page_start"):
                        end = source.get("page_end") or start
                        st.caption(f"문서 페이지 · PDF {start}쪽" if start == end else
                                   f"문서 페이지 · PDF {start}–{end}쪽")
                    elif source["source_file"].lower().endswith(".hwpx"):
                        places = source.get("locations") or []
                        if places and places[0].get("section_xml"):
                            place = places[0]
                            st.caption(f"HWPX 원문 위치 · {Path(place['section_xml']).stem} / 문단 {place['paragraph']}")
                        else:
                            st.caption("문서 페이지 · HWPX에서 확인할 수 없음")
                    st.html(highlighted_excerpt(source, question_text))
                    if source["excerpt_truncated"]:
                        st.caption("이 발췌문은 원문 일부입니다.")


with public_groq_limits:
    render_public_groq_limits()

if usage_panel is not None:
    with usage_panel:
        render_groq_usage()


st.divider()
st.caption("질문에 대한 답변은 Groq의 무료 플랜 내에서 오픈웨이트 모델(Qwen)의 한도 내에서 제공합니다.")
if missing:
    st.caption("앱 관리자 설정의 Secrets에서 다음 항목을 확인하세요. " + ", ".join(missing))
else:
    st.caption(f"설정된 모델 {os.environ['GROQ_MODEL']}")
