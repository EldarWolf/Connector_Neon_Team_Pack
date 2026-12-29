"""Durable delivery recovery state machine (no thread-local leaks)."""
import hashlib
import json

from ..jsonfmt import compact
from ..memory.model import utc_now
from ..store.db import transaction


def compute_request_key(commit_id: int, body: dict) -> str:
    messages = body.get('messages') if isinstance(body, dict) else []
    payload = compact({'commit_id': commit_id, 'messages': messages})
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()[:32]


class DeliveryStore:
    def __init__(self, db, lock=None):
        self.db = db
        self.lock = lock

    def lookup_completed(self, request_key: str) -> dict | None:
        with transaction(self.db, lock=self.lock):
            row = self.db.execute(
                "SELECT response_json FROM delivery_state WHERE request_key=? AND status='done'",
                (request_key,),
            ).fetchone()
            if row and row[0]:
                return json.loads(row[0])
            return None

    def mark_running(self, request_key: str, call_id: str) -> None:
        with transaction(self.db, lock=self.lock):
            self.db.execute(
                "INSERT OR REPLACE INTO delivery_state(request_key, status, call_id, response_json, error, updated_at) "
                "VALUES(?, 'running', ?, NULL, NULL, ?)",
                (request_key, call_id, utc_now()),
            )

    def mark_done(self, request_key: str, call_id: str, response: dict) -> None:
        with transaction(self.db, lock=self.lock):
            self.db.execute(
                "INSERT OR REPLACE INTO delivery_state(request_key, status, call_id, response_json, error, updated_at) "
                "VALUES(?, 'done', ?, ?, NULL, ?)",
                (request_key, call_id, json.dumps(response, ensure_ascii=False), utc_now()),
            )

    def mark_failed(self, request_key: str, call_id: str, error: str) -> None:
        with transaction(self.db, lock=self.lock):
            self.db.execute(
                "INSERT OR REPLACE INTO delivery_state(request_key, status, call_id, response_json, error, updated_at) "
                "VALUES(?, 'failed', ?, NULL, ?, ?)",
                (request_key, call_id, error[:500], utc_now()),
            )
