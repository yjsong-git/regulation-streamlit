# 해외사무소 규정 검색

## 로컬 실행

```bash
python -m pip install -r requirements.txt
python -m streamlit run streamlit_app.py
```

모의 출장 규정을 기본으로 불러옵니다. 화면에서 “출장 신청은 언제까지 해야 하나요?”를 검색해 보세요.

## GitHub와 Streamlit Community Cloud

이 프로젝트 디렉터리만 GitHub 저장소에 등록합니다. Streamlit Community Cloud의 **Create app**에서 저장소와 브랜치를 선택하고 메인 파일을 `streamlit_app.py`로 지정합니다. Groq 답변을 활성화하려면 앱의 **Settings → Secrets**에 다음 값을 저장합니다. 모델은 Groq 계정에서 사용 가능한 JSON 모드 지원 모델 ID를 지정합니다.

```toml
GROQ_API_KEY = "키"
GROQ_MODEL = "모델 ID"
```

Streamlit은 최상위 Secrets 값을 환경 변수로 제공합니다. 키를 설정하지 않아도 검색을 사용할 수 있습니다.

## 내부 운영

내규는 인증 및 접근권한이 적용된 내부 환경에서 제공하세요. 원본, 전처리 JSON, SQLite DB를 GitHub에 커밋하지 마세요. 등록과 승인 명령은 동일한 DB 경로를 사용합니다.

```bash
export REGULATION_DB=/path/to/internal.sqlite3
python -m regulation_ingest.ingest "/path/to/regulation.hwpx" --doc-id overseas-rules --kind regulation --output /path/to/manifest.json
python -m regulation_agent.app register /path/to/manifest.json
python -m regulation_agent.app approve overseas-rules '출력된 버전 ID' '확인한 시행일 YYYY-MM-DD'
INTERNAL_REGULATION_DB="$REGULATION_DB" python -m streamlit run streamlit_app.py
```

내부 DB 검색의 Groq 기능은 기본으로 꺼져 있습니다. 외부 전송이 승인된 경우에만 서버에서 `ALLOW_INTERNAL_GROQ=1`을 설정합니다. 이 패키지에는 사내 인증과 문서별 권한 시스템은 포함되어 있지 않습니다.
