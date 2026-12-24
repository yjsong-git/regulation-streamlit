"""Temporary search indexes for a single Streamlit session."""
from contextlib import closing
from datetime import date
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from uuid import uuid4

from regulation_agent.app import approve, database, register, use_database
from regulation_ingest.ingest import ingest

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_SESSION_UPLOADS = 5


class SessionRegulations:
    def __init__(self, base_path):
        self.directory = TemporaryDirectory(prefix="regulation-session-")
        self.path = Path(self.directory.name) / "regulations.sqlite3"
        self.count = 0
        with use_database(base_path), closing(database()) as base:
            with closing(sqlite3.connect(self.path)) as local:
                base.backup(local)

    def add(self, filename, contents, revision_date, kind, existing_id=None):
        if self.count >= MAX_SESSION_UPLOADS:
            raise ValueError("세션당 규정은 최대 5개까지 추가할 수 있습니다.")
        if len(contents) > MAX_FILE_BYTES:
            raise ValueError("파일 크기는 최대 10MB입니다.")
        name = Path(filename.replace("\\", "/")).name
        if Path(name).suffix.lower() not in {".hwpx", ".pdf"}:
            raise ValueError("HWPX 또는 PDF 파일을 선택하세요.")

        with TemporaryDirectory(dir=self.directory.name) as staging:
            source = Path(staging) / name
            source.write_bytes(contents)
            manifest = ingest(source, doc_id=existing_id or f"session-{uuid4().hex}",
                              kind=kind, revision_date=revision_date.isoformat() if revision_date else None)
        document = manifest["document"]
        if not document["revision_date"]:
            raise ValueError("파일명에서 개정일을 확인할 수 없습니다. 개정일을 입력하세요.")
        effective_date = date.fromisoformat(document["revision_date"])
        document["effective_date"] = effective_date.isoformat()
        document["date_note"] = "세션 업로드 · 개정일을 앱의 검색 적용일로 사용"

        with use_database(self.path), closing(database()) as db:
            if existing_id:
                current = db.execute("""SELECT MAX(effective_date) FROM versions
                    WHERE doc_id=? AND approved=1""", (existing_id,)).fetchone()[0]
                if current and effective_date.isoformat() <= current:
                    raise ValueError("개정본의 시행일은 등록된 최신 시행일보다 뒤여야 합니다.")
        with use_database(self.path):
            register(manifest)
            approve(document["doc_id"], document["version_id"], effective_date)
        self.count += 1
        return document["title"], len(manifest["chunks"]), manifest["warnings"]

    def close(self):
        self.directory.cleanup()
