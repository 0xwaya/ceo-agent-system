"""Score a product proposal. Rejected proposals are remembered and not re-added.

Scoring is a deterministic check of three facts the caller supplies: a genuine
gap, a real daily user, and whether the product sells without Edward. Categories
are saas, dev_tool, and integration_bridge. This module does not call a model.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

CATEGORIES = ("saas", "dev_tool", "integration_bridge")

CATEGORY_REASON = "category must be saas, dev_tool, or integration_bridge"
GAP_REASON = "no genuine gap"
USER_REASON = "no real daily user"
SELL_REASON = "does not sell without Edward"

_PRODUCT_CRITERIA = ("genuine_gap", "real_daily_user", "sells_without_edward")

_GENERIC_DAILY_USERS = frozenset(
    {
        "a user",
        "anyone",
        "anybody",
        "customer",
        "customers",
        "daily user",
        "daily users",
        "edward",
        "edward mercado",
        "end user",
        "end users",
        "everyone",
        "founder",
        "me",
        "myself",
        "n/a",
        "na",
        "none",
        "our users",
        "owner",
        "people",
        "real user",
        "real users",
        "someone",
        "somebody",
        "tbd",
        "the founder",
        "the owner",
        "the user",
        "unknown",
        "user",
        "users",
    }
)

# A daily-user string made only of these words is still Edward, not a customer.
_EDWARD_ONLY_WORDS = frozenset(
    {
        "a",
        "an",
        "app",
        "daily",
        "day",
        "edward",
        "every",
        "founder",
        "himself",
        "it",
        "mercado",
        "owner",
        "product",
        "the",
        "tool",
        "use",
        "used",
        "uses",
        "using",
    }
)


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def task_key(title: str) -> str:
    """Identity of a proposal or task title. Case and extra space do not matter."""
    return " ".join(title.casefold().split())


def _collapsed(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())


@dataclass(frozen=True)
class Proposal:
    """A product idea with the facts the scorer checks. Not a prompt."""

    title: str
    category: str
    genuine_gap: bool
    gap_evidence: str
    daily_user: str
    sells_without_edward: bool


@dataclass(frozen=True)
class Score:
    accepted: bool
    score: int
    criteria: dict[str, bool]
    reasons: tuple[str, ...]
    key: str
    already_rejected: bool

    def as_dict(self) -> dict:
        return {
            "accepted": self.accepted,
            "score": self.score,
            "criteria": dict(self.criteria),
            "reasons": list(self.reasons),
            "key": self.key,
            "already_rejected": self.already_rejected,
        }


class RejectionLog:
    """Append-only JSONL of rejected proposals. Read it before accepting."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def read(self) -> list[dict]:
        if not self.path.exists():
            return []
        rows: list[dict] = []
        for line_number, raw in enumerate(self.path.read_text(encoding="utf-8").splitlines(), 1):
            line = raw.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Unreadable rejection log line {line_number}") from exc
            if not isinstance(row, dict) or not isinstance(row.get("key"), str):
                raise ValueError(f"Unreadable rejection log line {line_number}")
            rows.append(row)
        return rows

    def find(self, key: str) -> dict | None:
        for row in self.read():
            if row.get("key") == key:
                return row
        return None

    def remember(self, *, title: str, category: str, reasons: list[str], criteria: dict) -> bool:
        """Append one rejection. Return False when that title was already logged."""
        key = task_key(title)
        if not key or self.find(key) is not None:
            return False
        row = {
            "category": category,
            "criteria": criteria,
            "key": key,
            "reasons": list(reasons),
            "rejected_at": _timestamp(),
            "title": _collapsed(title),
        }
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, sort_keys=True) + "\n")
        self.path.chmod(0o600)
        return True


def _real_daily_user(value: object) -> bool:
    text = _collapsed(value).casefold()
    if text in _GENERIC_DAILY_USERS or len(text) < 12:
        return False
    words = [word.strip(".,") for word in text.split()]
    if len(words) < 2:
        return False
    if "edward" in words and all(word in _EDWARD_ONLY_WORDS for word in words):
        return False
    return True


def _criteria(proposal: Proposal) -> tuple[dict[str, bool], list[str]]:
    gap = proposal.genuine_gap is True and len(_collapsed(proposal.gap_evidence)) >= 12
    daily_user = _real_daily_user(proposal.daily_user)
    sells = proposal.sells_without_edward is True
    category_ok = proposal.category in CATEGORIES
    criteria = {
        "category": category_ok,
        "genuine_gap": gap,
        "real_daily_user": daily_user,
        "sells_without_edward": sells,
    }
    reasons: list[str] = []
    if not category_ok:
        reasons.append(CATEGORY_REASON)
    if not gap:
        reasons.append(GAP_REASON)
    if not daily_user:
        reasons.append(USER_REASON)
    if not sells:
        reasons.append(SELL_REASON)
    return criteria, reasons


def score_proposal(proposal: Proposal, log: RejectionLog) -> Score:
    """Read the rejection log first. A known rejection is not accepted or re-logged."""
    if not isinstance(proposal, Proposal):
        raise ValueError("A proposal is required")
    title = _collapsed(proposal.title)
    if len(title) < 3:
        raise ValueError("Title is required")
    key = task_key(title)
    previous = log.find(key)
    if previous is not None:
        stored = previous.get("reasons") or []
        reasons = tuple(stored) if isinstance(stored, list) else ()
        return Score(
            accepted=False,
            score=0,
            criteria={},
            reasons=reasons,
            key=key,
            already_rejected=True,
        )
    criteria, reasons = _criteria(proposal)
    points = sum(1 for name in _PRODUCT_CRITERIA if criteria[name])
    accepted = points == len(_PRODUCT_CRITERIA) and criteria["category"]
    if not accepted:
        log.remember(
            title=title,
            category=proposal.category if isinstance(proposal.category, str) else "",
            reasons=reasons,
            criteria=criteria,
        )
    return Score(
        accepted=accepted,
        score=points,
        criteria=criteria,
        reasons=tuple(reasons),
        key=key,
        already_rejected=False,
    )
