"""Keep the latest Groq rate-limit headers in process memory for administrators."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re
from threading import Lock

_DURATION = re.compile(r"(\d+(?:\.\d+)?)(ms|s|m|h|d)")
_FACTORS = {"ms": .001, "s": 1, "m": 60, "h": 3600, "d": 86400}
_lock = Lock()
_latest = {}


@dataclass(frozen=True)
class Limit:
    remaining: int | None
    total: int | None
    resets_at: datetime | None


@dataclass(frozen=True)
class Snapshot:
    received_at: datetime
    status: int
    requests: Limit
    tokens: Limit


def _number(value):
    return int(value) if value and re.fullmatch(r"\d{1,15}", value.strip()) else None


def _reset(value, received_at):
    value = (value or "").strip()
    if not value or len(value) > 50:
        return None
    parts = _DURATION.findall(value)
    if not parts or "".join(number + unit for number, unit in parts) != value:
        return None
    try:
        seconds = sum(float(number) * _FACTORS[unit] for number, unit in parts)
        return received_at + timedelta(seconds=seconds)
    except OverflowError:
        return None


def record_groq_usage(model, response):
    if not (response.is_success or response.status_code == 429):
        return
    received = datetime.now(timezone.utc)

    def read(suffix):
        return Limit(
            _number(response.headers.get(f"x-ratelimit-remaining-{suffix}")),
            _number(response.headers.get(f"x-ratelimit-limit-{suffix}")),
            _reset(response.headers.get(f"x-ratelimit-reset-{suffix}"), received),
        )

    snapshot = Snapshot(received, response.status_code, read("requests"), read("tokens"))
    with _lock:
        previous = _latest.get(model)
        if previous is None or received >= previous.received_at:
            _latest[model] = snapshot


def latest_groq_usage(model):
    with _lock:
        return _latest.get(model)


@dataclass(frozen=True)
class Failure:
    received_at: datetime
    stage: str
    status: int | None
    code: str


_failures = {}


def record_groq_failure(model, stage, code, status=None):
    failure = Failure(datetime.now(timezone.utc), stage, status, code)
    with _lock:
        _failures[model] = failure


def latest_groq_failure(model):
    with _lock:
        return _failures.get(model)


def groq_error_code(response):
    """Extract a structured identifier, without retaining messages or response bodies."""
    try:
        payload = response.json()
    except ValueError:
        return None
    error = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(error, dict):
        return None
    for field in ("code", "type"):
        value = error.get(field)
        if isinstance(value, str) and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,59}", value):
            return value
    return None
