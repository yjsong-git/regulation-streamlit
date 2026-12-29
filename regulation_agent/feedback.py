"""Store one anonymous rating per displayed answer."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3

import psycopg
from psycopg.rows import dict_row


class FeedbackStorageError(RuntimeError):
    """Feedback could not be stored or read."""


@contextmanager
def feedback_database():
    dsn = os.environ.get("REGULATION_FEEDBACK_DATABASE_URL", "").strip()
    try:
        if dsn:
            with psycopg.connect(dsn, connect_timeout=10, sslmode="require", row_factory=dict_row) as db:
                initialize(db, postgres=True)
                yield db, "%s"
        else:
            path = Path(os.environ.get("REGULATION_FEEDBACK_DB", "regulation-feedback.sqlite3"))
            with closing(sqlite3.connect(path)) as db, db:
                db.row_factory = sqlite3.Row
                initialize(db)
                yield db, "?"
    except (sqlite3.Error, psycopg.Error):
        # Driver messages can include connection details. Keep them out of the UI.
        raise FeedbackStorageError("평가 저장소에 연결하거나 데이터를 처리할 수 없습니다.") from None


def initialize(db, *, postgres=False):
    if postgres:
        # Serialize the first table creation across concurrent Streamlit sessions.
        db.execute("SELECT pg_advisory_xact_lock(795104630)")
    db.execute("""CREATE TABLE IF NOT EXISTS feedback (
        answer_id TEXT PRIMARY KEY,
        rating TEXT NOT NULL CHECK (rating IN ('up', 'down')),
        created_at TEXT NOT NULL,
        question TEXT, answer TEXT, as_of TEXT, model TEXT,
        source_ids TEXT)""")


def save_feedback(answer_id, rating, question, displayed_answer, result):
    down = rating == "down"
    with feedback_database() as (db, marker):
        values = ", ".join([marker] * 8)
        db.execute(f"""INSERT INTO feedback
            (answer_id, rating, created_at, question, answer, as_of, model, source_ids)
            VALUES ({values})
            ON CONFLICT(answer_id) DO NOTHING""", (
                answer_id, rating, datetime.now(timezone.utc).isoformat(),
                question if down else None, displayed_answer if down else None,
                result["as_of"] if down else None,
                (result.get("model") or result.get("requested_model")) if down else None,
                json.dumps([source["chunk_id"] for source in result["sources"]],
                           ensure_ascii=False) if down else None,
            ))


def feedback_report():
    with feedback_database() as (db, _):
        counts = {"up": 0, "down": 0}
        counts.update({row["rating"]: row["total"] for row in db.execute(
            "SELECT rating, count(*) AS total FROM feedback GROUP BY rating")})
        negatives = [dict(row) for row in db.execute("""SELECT created_at, question,
            answer, as_of, model, source_ids FROM feedback WHERE rating='down'
            ORDER BY created_at DESC""")]
        for entry in negatives:
            entry["source_ids"] = json.loads(entry["source_ids"])
    return {"counts": counts, "negative_feedback": negatives}


if __name__ == "__main__":
    print(json.dumps(feedback_report(), ensure_ascii=False, indent=2))
