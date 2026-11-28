"""SQLite backlog for Wayalabs. One open task is enforced by the store.

The database lives in the repo runtime directory, data/runtime/wayalabs.db,
unless APP_RUNTIME_DIR or an explicit path overrides it. Rejected titles are
written beside it to rejections.jsonl.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from wayalabs.identity import PRINCIPAL, require_owner, require_principal
from wayalabs.score import CATEGORIES, RejectionLog, task_key

STATUSES = ("todo", "in_progress", "review", "done", "blocked")
OPEN_STATUSES = ("in_progress", "review")
DECISIONS = ("ship", "reject")

_WRITABLE = {
    "artifact_links",
    "blocked_reason",
    "decision",
    "decision_note",
    "estimate",
    "score",
    "score_detail",
    "status",
    "updated_at",
}

_SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    owner_agent TEXT NOT NULL,
    principal TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('todo', 'in_progress', 'review', 'done', 'blocked')
    ),
    acceptance_criteria TEXT NOT NULL,
    artifact_links TEXT NOT NULL,
    estimate TEXT,
    score INTEGER,
    score_detail TEXT,
    category TEXT,
    decision TEXT,
    decision_note TEXT,
    blocked_reason TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (
        (decision IS NULL AND status != 'done')
        OR (decision IN ('ship', 'reject') AND status = 'done')
    ),
    CHECK (score IS NULL OR score >= 0)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_task
ON tasks ((CASE WHEN status IN ('in_progress', 'review') THEN 1 END));
"""

# Backlog data. These are existing facts, not prompts and not deploy instructions.
_SEED = (
    {
        "id": "ai-factory",
        "title": "Finish AI Factory",
        "owner_agent": "builder",
        "status": "in_progress",
        "acceptance_criteria": (
            "Continue the unfinished AI Factory prototype. The Vercel deploy in "
            "0xwaya/wayalabs prototypes/ai-factory is not finished."
        ),
        "artifact_links": ["0xwaya/wayalabs/prototypes/ai-factory"],
        "estimate": "Unfinished prototype already in progress. Remaining work stays private.",
        "score": 3,
        "category": None,
    },
    {
        "id": "echo-hosting-plan",
        "title": "OpenClaw Echo hosting plan",
        "owner_agent": "research_lead",
        "status": "todo",
        "acceptance_criteria": (
            "Produce a hosting plan for OpenClaw Echo. Oracle free tier has expired "
            "and regional capacity is insufficient. Do not deploy Echo. Do not choose a host."
        ),
        "artifact_links": [],
        "estimate": None,
        "score": 2,
        "category": None,
    },
)


def runtime_dir() -> Path:
    """Existing runtime directory. APP_RUNTIME_DIR overrides data/runtime."""
    override = os.getenv("APP_RUNTIME_DIR", "").strip()
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[1] / "data" / "runtime"


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text(value: object, label: str, *, minimum: int = 1, limit: int = 2000) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} is required")
    text = " ".join(value.split())
    if len(text) < minimum:
        raise ValueError(f"{label} is required")
    if len(text) > limit:
        raise ValueError(f"{label} is too long")
    return text


def _score_value(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("Score must be a non-negative integer")
    return value


def _links(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str) or not isinstance(value, (list, tuple)):
        raise ValueError("Artifact links must be a list of strings")
    links: list[str] = []
    for item in value:
        links.append(_text(item, "Artifact link", limit=500))
    return links


def _public(row: sqlite3.Row) -> dict:
    task = dict(row)
    task["artifact_links"] = json.loads(task["artifact_links"])
    detail = task.get("score_detail")
    task["score_detail"] = json.loads(detail) if detail else None
    return task


class TaskQueue:
    """Durable task store. Status moves todo → in progress → review → done."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        seed: bool = True,
        rejections_path: str | Path | None = None,
    ):
        owns_runtime = path is None
        self.path = Path(path) if path is not None else runtime_dir() / "wayalabs.db"
        parent = self.path.parent
        created_parent = not parent.exists()
        parent.mkdir(parents=True, exist_ok=True)
        # Only a runtime directory this package creates is tightened.
        # An existing shared parent, including /tmp, keeps its mode.
        if owns_runtime and created_parent:
            parent.chmod(0o700)
        log_path = (
            Path(rejections_path)
            if rejections_path is not None
            else self.path.parent / "rejections.jsonl"
        )
        self.rejections = RejectionLog(log_path)
        with closing(self.connect()) as db:
            db.executescript(_SCHEMA)
        self.path.chmod(0o600)
        if seed:
            self.seed_backlog()

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    def seed_backlog(self) -> list[dict]:
        """Insert the AI Factory and Echo plan tasks when the store is empty."""
        now = _timestamp()
        detail = json.dumps({"source": "backlog_seed", "note": "Backlog order. Not a model score."})
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            count = db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
            if count:
                return []
            for item in _SEED:
                db.execute(
                    """
                    INSERT INTO tasks (
                        id, title, owner_agent, principal, status, acceptance_criteria,
                        artifact_links, estimate, score, score_detail, category, decision,
                        decision_note, blocked_reason, created_at, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        item["id"],
                        item["title"],
                        require_owner(item["owner_agent"]),
                        PRINCIPAL,
                        item["status"],
                        item["acceptance_criteria"],
                        json.dumps(item["artifact_links"]),
                        item["estimate"],
                        item["score"],
                        detail,
                        item["category"],
                        None,
                        None,
                        None,
                        now,
                        now,
                    ),
                )
        return self.list_tasks()

    def add(
        self,
        *,
        title: str,
        owner_agent: str,
        acceptance_criteria: str,
        score: int,
        artifact_links: list[str] | None = None,
        score_detail: dict | None = None,
        category: str | None = None,
        principal: str = PRINCIPAL,
        estimate: str | None = None,
        task_id: str | None = None,
    ) -> dict:
        """Add a scored todo. A missing score is rejected; the loop cannot schedule it."""
        cleaned_title = _text(title, "Title", minimum=3, limit=200)
        owner = require_owner(owner_agent)
        principal_id = require_principal(principal)
        criteria = _text(acceptance_criteria, "Acceptance criteria", minimum=12)
        links = _links(artifact_links)
        if category is not None and category not in CATEGORIES:
            raise ValueError("Unknown proposal category")
        points = _score_value(score)
        if estimate is not None:
            estimate = _text(estimate, "Estimate", limit=500)
        if score_detail is not None and not isinstance(score_detail, dict):
            raise ValueError("Score detail must be an object")
        identifier = task_id or uuid4().hex
        now = _timestamp()
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if _title_taken(db, cleaned_title):
                raise ValueError("A task with this title already exists")
            db.execute(
                """
                INSERT INTO tasks (
                    id, title, owner_agent, principal, status, acceptance_criteria,
                    artifact_links, estimate, score, score_detail, category, decision,
                    decision_note, blocked_reason, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    identifier,
                    cleaned_title,
                    owner,
                    principal_id,
                    "todo",
                    criteria,
                    json.dumps(links),
                    estimate,
                    points,
                    json.dumps(score_detail) if score_detail is not None else None,
                    category,
                    None,
                    None,
                    None,
                    now,
                    now,
                ),
            )
        return self.get(identifier)

    def get(self, task_id: str) -> dict:
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise LookupError("Task not found")
        return _public(row)

    def find_by_title(self, title: str) -> dict | None:
        key = task_key(title)
        with closing(self.connect()) as db:
            rows = db.execute("SELECT * FROM tasks").fetchall()
        for row in rows:
            if task_key(row["title"]) == key:
                return _public(row)
        return None

    def list_tasks(self, status: str | None = None) -> list[dict]:
        with closing(self.connect()) as db:
            if status is None:
                rows = db.execute("SELECT * FROM tasks ORDER BY created_at ASC, id ASC").fetchall()
            else:
                if status not in STATUSES:
                    raise ValueError("Unknown task status")
                rows = db.execute(
                    "SELECT * FROM tasks WHERE status=? ORDER BY created_at ASC, id ASC",
                    (status,),
                ).fetchall()
        return [_public(row) for row in rows]

    def active(self) -> dict | None:
        """The single in-progress or in-review task, if there is one."""
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT * FROM tasks WHERE status IN ('in_progress', 'review') LIMIT 1"
            ).fetchone()
        return _public(row) if row is not None else None

    def set_score(self, task_id: str, score: int, score_detail: dict | None = None) -> dict:
        """Record a score on a todo or blocked task so the loop can schedule it."""
        points = _score_value(score)
        if score_detail is not None and not isinstance(score_detail, dict):
            raise ValueError("Score detail must be an object")

        def apply(task: dict, db: sqlite3.Connection) -> dict:
            del db
            if task["status"] not in ("todo", "blocked"):
                raise ValueError("Only a waiting task can be scored")
            changes: dict = {"score": points}
            if score_detail is not None:
                changes["score_detail"] = score_detail
            return changes

        return self._mutate(task_id, apply)

    def next_todo(self) -> dict | None:
        """Highest scored todo."""
        with closing(self.connect()) as db:
            row = db.execute(
                """
                SELECT * FROM tasks
                WHERE status='todo' AND score IS NOT NULL
                ORDER BY score DESC, created_at ASC, id ASC
                LIMIT 1
                """
            ).fetchone()
        return _public(row) if row is not None else None

    def estimate(self, task_id: str, estimate: str) -> dict:
        text = _text(estimate, "Estimate", limit=500)

        def apply(task: dict, db: sqlite3.Connection) -> dict:
            del db
            if task["status"] != "todo":
                raise ValueError("Only a todo can be estimated")
            return {"estimate": text}

        return self._mutate(task_id, apply)

    def assign(self, task_id: str) -> dict:
        """Move a scored, estimated todo to in progress. Refuse a second open task."""

        def apply(task: dict, db: sqlite3.Connection) -> dict:
            if task["status"] != "todo":
                raise ValueError("Only a todo can be assigned")
            if not (task.get("estimate") or "").strip():
                raise ValueError("Estimate the task before assigning it")
            if task.get("score") is None:
                raise ValueError("Only a scored todo can be assigned")
            open_row = db.execute(
                "SELECT id FROM tasks WHERE status IN ('in_progress', 'review')"
            ).fetchone()
            if open_row is not None:
                raise ValueError("A task is already open")
            return {"status": "in_progress"}

        return self._mutate(task_id, apply)

    def submit_for_review(self, task_id: str) -> dict:
        def apply(task: dict, db: sqlite3.Connection) -> dict:
            del db
            if task["status"] != "in_progress":
                raise ValueError("Only in-progress work can move to review")
            return {"status": "review"}

        return self._mutate(task_id, apply)

    def ship(self, task_id: str, note: str = "") -> dict:
        """Record a ship decision. The task must already be in review."""
        return self._decide(task_id, "ship", note)

    def reject(self, task_id: str, note: str) -> dict:
        """Record a reject decision and remember the title so it is not re-added."""
        reason = _text(note, "Reject reason", minimum=8)
        task = self._decide(task_id, "reject", reason)
        self.rejections.remember(
            title=task["title"],
            category=task.get("category") or "",
            reasons=[reason],
            criteria={"decision": False},
        )
        return self.get(task_id)

    def block(self, task_id: str, reason: str) -> dict:
        text = _text(reason, "Blocked reason", minimum=8)

        def apply(task: dict, db: sqlite3.Connection) -> dict:
            del db
            if task["status"] not in OPEN_STATUSES:
                raise ValueError("Only the open task can be blocked")
            return {"status": "blocked", "blocked_reason": text}

        return self._mutate(task_id, apply)

    def resume(self, task_id: str, *, to: str = "todo") -> dict:
        """Return a blocked task to the loop.

        ``todo`` puts it back in the scored queue. ``in_progress`` continues it
        immediately, and only when no other task is open.
        """
        if to not in ("todo", "in_progress"):
            raise ValueError("A blocked task resumes to todo or in progress")

        def apply(task: dict, db: sqlite3.Connection) -> dict:
            if task["status"] != "blocked":
                raise ValueError("Only a blocked task can be resumed")
            if to == "todo":
                return {"status": "todo", "blocked_reason": None}
            if not (task.get("estimate") or "").strip():
                raise ValueError("Estimate the task before assigning it")
            if task.get("score") is None:
                raise ValueError("Only a scored todo can be assigned")
            open_row = db.execute(
                "SELECT id FROM tasks WHERE status IN ('in_progress', 'review')"
            ).fetchone()
            if open_row is not None:
                raise ValueError("A task is already open")
            return {"status": "in_progress", "blocked_reason": None}

        return self._mutate(task_id, apply)

    def add_artifact(self, task_id: str, link: str) -> dict:
        cleaned = _text(link, "Artifact link", limit=500)

        def apply(task: dict, db: sqlite3.Connection) -> dict:
            del db
            links = list(task["artifact_links"])
            if cleaned not in links:
                links.append(cleaned)
            return {"artifact_links": links}

        return self._mutate(task_id, apply)

    def _decide(self, task_id: str, decision: str, note: str) -> dict:
        if decision not in DECISIONS:
            raise ValueError("Decision must be ship or reject")
        cleaned = note.strip() or None

        def apply(task: dict, db: sqlite3.Connection) -> dict:
            del db
            if task["status"] != "review":
                raise ValueError("Ship or reject is decided from review")
            return {"status": "done", "decision": decision, "decision_note": cleaned}

        return self._mutate(task_id, apply)

    def _mutate(self, task_id: str, apply) -> dict:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise LookupError("Task not found")
            changes = apply(_public(row), db)
            if not isinstance(changes, dict) or not changes:
                raise ValueError("No task update")
            changes["updated_at"] = _timestamp()
            unknown = set(changes) - _WRITABLE
            if unknown:
                raise ValueError("Unknown task fields")
            columns = list(changes)
            values = [_stored(column, changes[column]) for column in columns]
            assignments = ", ".join(f"{column}=?" for column in columns)
            try:
                db.execute(
                    f"UPDATE tasks SET {assignments} WHERE id=?",
                    (*values, task_id),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("A task is already open") from exc
        return self.get(task_id)


def _stored(column: str, value: object) -> object:
    if column == "artifact_links":
        return json.dumps(value)
    if column == "score_detail" and not isinstance(value, str):
        return json.dumps(value) if value is not None else None
    return value


def _title_taken(db: sqlite3.Connection, title: str) -> bool:
    key = task_key(title)
    rows = db.execute("SELECT title FROM tasks").fetchall()
    return any(task_key(row["title"]) == key for row in rows)
