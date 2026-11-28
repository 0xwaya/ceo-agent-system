"""One open Wayalabs task at a time. No model calls.

If a task is in progress or in review, keep it. Otherwise take the next scored
todo, estimate it before assignment, then follow assign → review → ship or
reject. Blocking parks the open task. Resume sends it back to todo, or to
in progress when nothing else is open.
"""

from __future__ import annotations

from pathlib import Path

from wayalabs.identity import Session, require_owner, wake_up
from wayalabs.queue import TaskQueue
from wayalabs.score import Proposal, score_proposal


class Loop:
    """Selects and records task transitions. It does not perform the work."""

    def __init__(self, queue: TaskQueue):
        self.queue = queue

    def step(self, estimate: str | None = None) -> dict:
        """Continue the open task, or estimate then assign the next scored todo."""
        active = self.queue.active()
        if active is not None:
            return {"action": "continue", "task": active}
        nxt = self.queue.next_todo()
        if nxt is None:
            return {"action": "idle", "task": None}
        if not (nxt.get("estimate") or "").strip():
            if not isinstance(estimate, str) or not estimate.strip():
                return {"action": "estimate_required", "task": nxt}
            return {"action": "estimate", "task": self.queue.estimate(nxt["id"], estimate)}
        return {"action": "assign", "task": self.queue.assign(nxt["id"])}

    def submit_for_review(self, task_id: str) -> dict:
        return self.queue.submit_for_review(task_id)

    def ship(self, task_id: str, note: str = "") -> dict:
        return self.queue.ship(task_id, note)

    def reject(self, task_id: str, note: str) -> dict:
        return self.queue.reject(task_id, note)

    def block(self, task_id: str, reason: str) -> dict:
        return self.queue.block(task_id, reason)

    def resume(self, task_id: str, *, to: str = "todo") -> dict:
        return self.queue.resume(task_id, to=to)

    def set_score(self, task_id: str, score: int, score_detail: dict | None = None) -> dict:
        return self.queue.set_score(task_id, score, score_detail)

    def propose(
        self,
        proposal: Proposal,
        *,
        owner: str,
        acceptance_criteria: str,
        artifact_links: list[str] | None = None,
    ) -> dict:
        """Score a proposal. Only an accepted, not-yet-rejected idea becomes a todo."""
        require_owner(owner)
        result = score_proposal(proposal, self.queue.rejections)
        if result.already_rejected:
            return {"action": "already_rejected", "score": result.as_dict(), "task": None}
        if not result.accepted:
            return {"action": "reject", "score": result.as_dict(), "task": None}
        existing = self.queue.find_by_title(proposal.title)
        if existing is not None:
            return {"action": "duplicate", "score": result.as_dict(), "task": existing}
        task = self.queue.add(
            title=proposal.title,
            owner_agent=owner,
            acceptance_criteria=acceptance_criteria,
            artifact_links=artifact_links,
            score=result.score,
            score_detail={"source": "score", "criteria": result.criteria},
            category=proposal.category,
        )
        return {"action": "accept", "score": result.as_dict(), "task": task}


def start(path: str | Path | None = None, *, seed: bool = True) -> tuple[Session, Loop]:
    """Wake Wayalabs and open its task loop. Does not call a model or deploy."""
    return wake_up(), Loop(TaskQueue(path, seed=seed))
