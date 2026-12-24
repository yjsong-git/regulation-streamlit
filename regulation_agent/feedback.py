"""Store one anonymous rating per displayed answer."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3


@contextmanager
def feedback_database():
    path = Path(os.environ.get("REGULATION_FEEDBACK_DB", "regulation-feedback.sqlite3"))
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS feedback (
            answer_id TEXT PRIMARY KEY,
            rating TEXT NOT NULL CHECK (rating IN ('up', 'down')),
            created_at TEXT NOT NULL,
            question TEXT, answer TEXT, as_of TEXT, model TEXT,
            source_ids TEXT)""")
        yield db


def save_feedback(answer_id, rating, question, displayed_answer, result):
    down = rating == "down"
    with feedback_database() as db:
        db.execute("""INSERT INTO feedback
            (answer_id, rating, created_at, question, answer, as_of, model, source_ids)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(answer_id) DO NOTHING""", (
                answer_id, rating, datetime.now(timezone.utc).isoformat(),
                question if down else None, displayed_answer if down else None,
                result["as_of"] if down else None,
                (result.get("model") or result.get("requested_model")) if down else None,
                json.dumps([source["chunk_id"] for source in result["sources"]],
                           ensure_ascii=False) if down else None,
            ))


def feedback_report():
    with feedback_database() as db:
        counts = {"up": 0, "down": 0}
        counts.update(dict(db.execute("SELECT rating, count(*) FROM feedback GROUP BY rating")))
        negatives = [dict(row) for row in db.execute("""SELECT created_at, question,
            answer, as_of, model, source_ids FROM feedback WHERE rating='down'
            ORDER BY created_at DESC""")]
        for entry in negatives:
            entry["source_ids"] = json.loads(entry["source_ids"])
    return {"counts": counts, "negative_feedback": negatives}


if __name__ == "__main__":
    print(json.dumps(feedback_report(), ensure_ascii=False, indent=2))
