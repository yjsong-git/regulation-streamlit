# 해외사무소 규정 검색

## 로컬 실행

```bash
python -m pip install -r requirements.txt
python -m streamlit run streamlit_app.py
```

포함된 원본 6개에서 SQLite DB를 생성하고 시행일이 확인된 규정을 검색합니다. 화면에서 “공용차량 운행일지 작성 방식”을 검색해 보세요.

## GitHub와 Streamlit Community Cloud

이 저장소에는 내부 규정 원본이 포함되어 있습니다. 운영 시 조직에서 허용한 공개 범위와 직원 접근권한을 적용하세요. Streamlit Community Cloud의 **Create app**에서 저장소와 브랜치를 선택하고 메인 파일을 `streamlit_app.py`로 지정합니다. Groq 답변을 활성화하려면 외부 전송이 허용된 환경에서 앱의 **Settings → Secrets**에 다음 값을 저장합니다. 모델은 Groq 계정에서 사용 가능한 JSON 모드 지원 모델 ID를 지정합니다.

```toml
GROQ_API_KEY = "키"
GROQ_MODEL = "모델 ID"
ALLOW_INTERNAL_GROQ = "1"
```

Streamlit은 최상위 Secrets 값을 환경 변수로 제공합니다. 세 설정이 모두 있으면 답변 생성이 기본 선택됩니다. 설정이 없거나 Groq 호출에 실패하면 답변 영역에 검색된 규정 원문을 표시합니다.

## 내부 운영

내규는 인증 및 접근권한이 적용된 내부 환경에서 제공하세요. 전처리 JSON, SQLite DB, API 키는 커밋하지 않습니다. 등록과 승인 명령은 동일한 DB 경로를 사용합니다.

```bash
export REGULATION_DB=/path/to/internal.sqlite3
python -m regulation_ingest.ingest "/path/to/regulation.hwpx" --doc-id overseas-rules --kind regulation --output /path/to/manifest.json
python -m regulation_agent.app register /path/to/manifest.json
python -m regulation_agent.app approve overseas-rules '출력된 버전 ID' '확인한 시행일 YYYY-MM-DD'
INTERNAL_REGULATION_DB="$REGULATION_DB" python -m streamlit run streamlit_app.py
```

내부 DB 검색의 Groq 기능은 기본으로 꺼져 있습니다. 외부 전송이 승인된 경우에만 서버에서 `ALLOW_INTERNAL_GROQ=1`을 설정합니다. 이 패키지에는 사내 인증과 문서별 권한 시스템은 포함되어 있지 않습니다.

## 포함된 내규 6건 일괄 전처리

`regulations/catalog.json`에서 파일과 문서 ID를 관리합니다. 파일을 개정본으로 교체할 때 문서 ID는 유지합니다. 저장소의 원문을 한 번에 전처리하고 SQLite에 검토 대기 상태로 등록합니다.

```bash
export REGULATION_DB=/path/to/internal.sqlite3
python -m regulation_agent.register_catalog regulations/catalog.json
```

출력에 각 문서의 버전 ID, 청크 수, 추출 경고가 표시됩니다. 위의 승인 명령으로 확인된 시행일을 적용한 뒤 내부 DB를 지정해 앱을 실행합니다. 승인하지 않은 원문과 청크는 직원 검색에 포함되지 않습니다. Community Cloud는 시작 시 원본 6개를 임시 SQLite에 등록합니다. 개정일을 앱의 검색 적용일로 사용합니다. 운영지원 매뉴얼의 적용일은 2025-01-01로 지정합니다. 개정일을 파일명에서 읽을 수 없는 개정본은 카탈로그에 revision_date를 지정합니다. 이 임시 DB는 재시작 때 다시 생성됩니다.

## 세션 전용 규정 업로드

화면의 **최신 규정 업로드**에서 HWPX 또는 텍스트가 있는 PDF, 개정일(파일명에서 확인하거나 직접 입력), 새 문서인지 기존 규정의 개정본인지를 지정합니다. 개정본은 선택한 규정의 최신 등록 시행일보다 뒤여야 하며 질문 기준일에 맞춰 적용합니다.

한 파일은 최대 10MB이며 세션당 최대 5개를 추가할 수 있습니다. 기존 SQLite 인덱스는 첫 업로드 때만 세션의 임시 디렉터리로 복사합니다. 원본 파일은 전처리 직후 제거하며 검색 인덱스는 다른 세션이나 GitHub와 공유하지 않습니다. **세션 업로드 모두 지우기**로 인덱스를 즉시 제거할 수 있습니다. 재접속으로 새 세션이 시작되면 재등록합니다.

업로드가 있는 세션에서 Groq은 기본으로 꺼집니다. 선택하면 질문과 검색된 규정 발췌문이 Groq에 전달됩니다.

## 답변 만족도 관리

답변당 한 번 만족 또는 불만족을 저장합니다. 불만족에는 질문, 실제 표시 답변, 기준일, 모델, 근거 ID를 기록합니다. 만족 건에는 질문과 답변을 기록하지 않습니다.

관리자만 결과를 내려받도록 Streamlit Secrets에 충분히 긴 무작위 `FEEDBACK_ADMIN_PASSWORD`를 지정합니다. 앱의 **답변 평가 관리**에서 비밀번호를 입력하면 집계와 불만족 사례를 JSON으로 내려받을 수 있습니다. 관리자 셸에서는 `python -m regulation_agent.feedback`로 같은 보고서를 확인합니다.

기본 파일은 `regulation-feedback.sqlite3`입니다. 서버가 읽고 쓸 수 있는 영구 볼륨이 있다면 `REGULATION_FEEDBACK_DB`에 파일 경로를 지정합니다. Streamlit Community Cloud의 로컬 파일은 재배포나 환경 교체 시 보존이 보장되지 않으므로 보고서를 정기적으로 내려받습니다. DB와 보고서는 개인정보 또는 내부 정보를 포함할 수 있으므로 저장소에 커밋하지 않습니다.

### Neon Free에 만족도 저장

Neon 콘솔에서 Free 프로젝트를 만든 뒤 **Connect → Pooled connection**의 PostgreSQL URL을 복사합니다. Streamlit 앱의 **Settings → Secrets** 최상위에 아래 값을 추가합니다.

```toml
REGULATION_FEEDBACK_DATABASE_URL = "postgresql://USER:PASSWORD@HOST/neondb?sslmode=require"
```

실제 URL은 GitHub나 채팅에 공유하지 않습니다. 앱은 첫 평가 저장 또는 관리자 보고서 조회 시 테이블을 생성합니다. 테이블 생성과 저장에 사용할 전용 DB 또는 역할을 사용합니다. URL을 미설정하면 기존 SQLite에 저장하고, URL이 설정됐지만 연결에 실패하면 저장 오류를 표시합니다. 기존 SQLite 기록은 자동으로 이전되지 않으므로 전환 전에 관리자 보고서를 내려받습니다.

### Q&A 참고자료

매뉴얼 유형의 HWPX·PDF에서 Q/A 또는 질문/답변 표지가 있는 항목을 인식해 검색용 질문과 표시용 답변을 분리합니다. 출처 패널은 원문을 보존합니다. 앱이 기본 제공 카탈로그를 읽는 경우 재시작할 때 다시 전처리합니다. 별도 운영 DB를 연결한 경우 기존 Q&A 파일을 새 전처리기로 다시 색인해야 적용됩니다.
