"""In-memory submission store + append-only JSONL audit log."""

import json
import os
import threading
from datetime import datetime, timezone

AUDIT_LOG_PATH = os.environ.get("AUDIT_LOG_PATH", "audit_log.jsonl")

_lock = threading.Lock()
_submissions = {}


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def save_submission(content_id, record):
    with _lock:
        _submissions[content_id] = record


def get_submission(content_id):
    with _lock:
        return _submissions.get(content_id)


def update_submission(content_id, **fields):
    with _lock:
        record = _submissions.get(content_id)
        if record is None:
            return None
        record.update(fields)
        return record


def append_log(entry):
    with _lock:
        with open(AUDIT_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")


def get_log(limit=50):
    if not os.path.exists(AUDIT_LOG_PATH):
        return []
    with open(AUDIT_LOG_PATH, "r", encoding="utf-8") as f:
        lines = [line for line in f if line.strip()]
    entries = [json.loads(line) for line in lines[-limit:]]
    return list(reversed(entries))
