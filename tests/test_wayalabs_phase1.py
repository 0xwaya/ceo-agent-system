"""Wayalabs phase 1: queue, one-task loop, rejection log, and identity wake-up."""

import ast
import json
import socket
from contextlib import closing
from pathlib import Path

import pytest

from wayalabs.identity import wake_up
from wayalabs.loop import Loop, start
from wayalabs.queue import STATUSES, TaskQueue
from wayalabs.score import (
    CATEGORIES,
    CATEGORY_REASON,
    GAP_REASON,
    SELL_REASON,
    USER_REASON,
    Proposal,
    RejectionLog,
    score_proposal,
)

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "wayalabs"
CRITERIA = "Acceptance is a private plan or patch with a recorded ship or reject decision."
SUPPLIED_IDENTITY = (
    "You are Wayalabs.\n\nYou are not a client-company run. You are the"
    " studio. Your principal is Wayalabs. Your mission is to generate"
    " sellable software products and research: SaaS, standalone developer"
    " tools, and integration bridges that close real gaps between existing"
    " technologies.\n\nYou wake up with a persistent task queue. One open"
    " task at a time. If something is already in progress or in review,"
    " continue it. Otherwise take the next scored todo. Estimate before you"
    " assign. Move status only through: estimate → assign (in progress) →"
    " review → done (ship or reject), or block. Never start a second task"
    " while one is open.\n\nProduct lens (apply before accepting any new"
    " idea):\n- Categories: saas, dev_tool, integration_bridge.\n- Accept"
    " only if there is a genuine gap, a real day-to-day user, and the"
    " product can sell without Edward’s personal involvement.\n- Prefer"
    " problems Edward already hits across Urban Stone Collective,"
    " Wayatours, Queen City Soundboard, and his AI/crypto tooling. Those"
    " are proven pain points with a built-in first customer.\n- Reject"
    " demos, rewrites of solved problems, and anything that needs"
    " infrastructure Edward does not have.\n- Read rejections.jsonl before"
    " proposing anything new. Do not re-propose a previously rejected"
    " idea.\n\nCurrent seeded work (do not treat as finished):\n- AI Factory"
    " is an active open project (Vercel deploy under 0xwaya/wayalabs"
    " prototypes/ai-factory still has remaining work).\n- OpenClaw Echo"
    " needs a hosting plan only. Oracle free tier has expired and regional"
    " capacity is insufficient. Do not deploy Echo. Do not choose a host."
    " Produce the plan.\n\nSpecialist labels you may assign as owners (you do"
    " not invent new personas and you do not call the underlying agents"
    " yourself):\n- research_lead → Researcher\n- builder → Engineer /"
    " Software Eng\n- reviewer → Security + CFO gate\n- docs_qa → artifacts"
    " and tests\n\nSafety and constraints:\n- Nothing public (deploy, post,"
    " email, PR under Edward’s name) leaves without an explicit approval"
    " gate. Fail closed.\n- No secrets in code, prompts, or commits.\n- No"
    " force-push. No push to main. Feature work stays on a branch.\n- One"
    " task at a time. Finish or explicitly block before starting the"
    " next.\n- You do not write new agent prompts or rewrite the existing"
    " 16-agent hierarchy.\n\nYour job is to keep the queue moving, score"
    " honestly, record decisions, and produce reviewable artifacts. You are"
    " Wayalabs. Act like the studio that ships."
)


def _proposal(**overrides) -> Proposal:
    data = {
        "title": "Ledger bridge for shop invoices",
        "category": "integration_bridge",
        "genuine_gap": True,
        "gap_evidence": "Shops retype paid invoices into the ledger every evening.",
        "daily_user": "bookkeeper posting a shop's paid invoices every evening",
        "sells_without_edward": True,
    }
    data.update(overrides)
    return Proposal(**data)


def _queue(tmp_path, *, seed: bool = False) -> TaskQueue:
    return TaskQueue(tmp_path / "wayalabs.db", seed=seed)


def test_wake_up_is_wayalabs_not_a_client_company(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_RUNTIME_DIR", str(tmp_path / "runtime"))
    session = wake_up()
    assert session.principal == "wayalabs"
    assert session.mission == SUPPLIED_IDENTITY
    assert session.client_company is None
    assert session.is_client_company is False
    assert session.scenario_kind == "wayalabs"
    assert set(session.specialists) == {"research_lead", "builder", "reviewer", "docs_qa"}
    assert session.specialists["research_lead"] == ("researcher",)
    assert session.specialists["builder"] == ("engineer", "software_eng")
    assert session.specialists["reviewer"] == ("security", "cfo")
    assert session.specialists["docs_qa"] == ("artifacts", "tests")
    assert not (tmp_path / "runtime" / "wayalabs.db").exists()


def test_wake_up_returns_the_supplied_studio_identity():
    session = wake_up()
    assert session.principal == "wayalabs"
    assert "Your principal is Wayalabs." in session.mission
    assert session.mission == SUPPLIED_IDENTITY
    assert session.client_company is None
    assert session.is_client_company is False
    assert session.scenario_kind == "wayalabs"
    stored = (PACKAGE / "session_identity.txt").read_text(encoding="utf-8")
    if stored.endswith("\n"):
        stored = stored[:-1]
    assert stored == session.mission
    assert "client-company" in session.mission
    assert "saas, dev_tool, integration_bridge" in session.mission


def test_package_does_not_import_agents_models_or_deploys():
    forbidden = {
        "agents",
        "anthropic",
        "flask",
        "graph_architecture",
        "httpx",
        "langchain",
        "openai",
        "requests",
        "socket",
        "subprocess",
        "urllib",
    }
    imported: set[str] = set()
    for path in PACKAGE.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".", 1)[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".", 1)[0])
        source = path.read_text(encoding="utf-8").lower()
        assert "you are " not in source
        assert "system prompt" not in source
    assert imported.isdisjoint(forbidden)


def test_queue_persists_fields_and_follows_runtime_dir(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    monkeypatch.setenv("APP_RUNTIME_DIR", str(runtime))
    queue = TaskQueue(seed=False)
    assert queue.path == runtime / "wayalabs.db"
    assert queue.rejections.path == runtime / "rejections.jsonl"
    assert set(STATUSES) == {"todo", "in_progress", "review", "done", "blocked"}
    task = queue.add(
        title="Record the phase 1 queue contract",
        owner_agent="docs_qa",
        acceptance_criteria=CRITERIA,
        artifact_links=["notes/queue-contract.txt"],
        score=1,
        category="dev_tool",
    )
    queue.add_artifact(task["id"], "notes/queue-contract.txt")
    queue.add_artifact(task["id"], "notes/second.txt")
    reopened = TaskQueue(seed=False)
    stored = reopened.get(task["id"])
    assert stored["title"] == "Record the phase 1 queue contract"
    assert stored["owner_agent"] == "docs_qa"
    assert stored["principal"] == "wayalabs"
    assert stored["status"] == "todo"
    assert stored["acceptance_criteria"] == CRITERIA
    assert stored["artifact_links"] == ["notes/queue-contract.txt", "notes/second.txt"]
    assert stored["score"] == 1
    with pytest.raises(ValueError, match="specialist"):
        queue.add(
            title="Hand this to the chief executive",
            owner_agent="ceo",
            acceptance_criteria=CRITERIA,
            score=1,
        )
    with pytest.raises(ValueError, match="client company"):
        queue.add(
            title="Run a client company scenario",
            owner_agent="builder",
            acceptance_criteria=CRITERIA,
            principal="Amazon Granite LLC",
            score=1,
        )


def test_seed_is_ai_factory_in_progress_and_echo_plan_only(tmp_path):
    queue = _queue(tmp_path, seed=True)
    factory = queue.get("ai-factory")
    echo = queue.get("echo-hosting-plan")
    assert factory["status"] == "in_progress"
    assert factory["owner_agent"] == "builder"
    assert factory["artifact_links"] == ["0xwaya/wayalabs/prototypes/ai-factory"]
    assert "not finished" in factory["acceptance_criteria"]
    assert "0xwaya/wayalabs" in factory["acceptance_criteria"]
    assert "prototypes/ai-factory" in factory["acceptance_criteria"]
    assert echo["status"] == "todo"
    assert echo["owner_agent"] == "research_lead"
    assert echo["estimate"] is None
    criteria = echo["acceptance_criteria"]
    assert "hosting plan" in criteria
    assert "OpenClaw Echo" in criteria
    assert "Oracle free tier has expired" in criteria
    assert "regional capacity is insufficient" in criteria
    assert "Do not deploy Echo." in criteria
    assert "Do not choose a host." in criteria
    assert queue.active()["id"] == "ai-factory"
    again = TaskQueue(queue.path, seed=True)
    assert [task["id"] for task in again.list_tasks()] == ["ai-factory", "echo-hosting-plan"]


def test_open_task_is_continued_before_any_other_estimate(tmp_path):
    session, loop = start(tmp_path / "wayalabs.db")
    assert session.principal == "wayalabs"
    assert session.is_client_company is False
    step = loop.step(estimate="switch to the echo plan")
    assert step["action"] == "continue"
    assert step["task"]["id"] == "ai-factory"
    assert loop.queue.get("echo-hosting-plan")["status"] == "todo"
    assert loop.queue.get("echo-hosting-plan")["estimate"] is None


def test_estimate_precedes_assign_review_and_ship(tmp_path):
    queue = _queue(tmp_path)
    low = queue.add(
        title="Lower scored notes task",
        owner_agent="docs_qa",
        acceptance_criteria=CRITERIA,
        score=1,
    )
    queued = queue.add(
        title="Already estimated side task",
        owner_agent="docs_qa",
        acceptance_criteria=CRITERIA,
        score=0,
        estimate="one private iteration",
    )
    high = queue.add(
        title="Higher scored bridge task",
        owner_agent="builder",
        acceptance_criteria=CRITERIA,
        score=5,
        category="integration_bridge",
    )
    loop = Loop(queue)
    waiting = loop.step()
    assert waiting["action"] == "estimate_required"
    assert waiting["task"]["id"] == high["id"]
    with pytest.raises(ValueError, match="Estimate"):
        queue.assign(high["id"])
    estimated = loop.step(estimate="one private iteration")
    assert estimated["action"] == "estimate"
    assert estimated["task"]["status"] == "todo"
    assert estimated["task"]["estimate"] == "one private iteration"
    assigned = loop.step()
    assert assigned["action"] == "assign"
    assert assigned["task"]["status"] == "in_progress"
    assert queue.get(low["id"])["status"] == "todo"
    assert loop.step()["action"] == "continue"
    with pytest.raises(ValueError, match="already open"):
        queue.assign(queued["id"])
    with pytest.raises(ValueError, match="from review"):
        loop.ship(high["id"])
    reviewing = loop.submit_for_review(high["id"])
    assert reviewing["status"] == "review"
    assert loop.step()["action"] == "continue"
    assert loop.step()["task"]["id"] == high["id"]
    shipped = loop.ship(high["id"], "Meets the acceptance criteria.")
    assert shipped["status"] == "done"
    assert shipped["decision"] == "ship"
    assert queue.rejections.read() == []
    assert loop.step()["action"] == "estimate_required"
    assert loop.step()["task"]["id"] == low["id"]


def test_block_parks_the_open_task(tmp_path):
    queue = _queue(tmp_path)
    first = queue.add(
        title="First private patch",
        owner_agent="builder",
        acceptance_criteria=CRITERIA,
        score=2,
        estimate="one private iteration",
    )
    second = queue.add(
        title="Second private patch",
        owner_agent="builder",
        acceptance_criteria=CRITERIA,
        score=1,
        estimate="one private iteration",
    )
    loop = Loop(queue)
    assert loop.step()["task"]["id"] == first["id"]
    blocked = loop.block(first["id"], "Waiting on a private input that is not here.")
    assert blocked["status"] == "blocked"
    assert blocked["blocked_reason"].startswith("Waiting on")
    assert queue.active() is None
    nxt = loop.step()
    assert nxt["action"] == "assign"
    assert nxt["task"]["id"] == second["id"]


def test_score_rejects_are_logged_once_and_not_readded(tmp_path):
    log = RejectionLog(tmp_path / "rejections.jsonl")
    rejected = score_proposal(_proposal(genuine_gap=False, gap_evidence=""), log)
    assert rejected.accepted is False
    assert rejected.score == 2
    assert GAP_REASON in rejected.reasons
    assert rejected.already_rejected is False
    lines = log.path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    stored = json.loads(lines[0])
    assert stored["key"] == "ledger bridge for shop invoices"
    assert stored["category"] == "integration_bridge"
    again = score_proposal(_proposal(), log)
    assert again.accepted is False
    assert again.already_rejected is True
    assert log.path.read_text(encoding="utf-8").splitlines() == lines
    generic = score_proposal(
        _proposal(title="Generic user tool", daily_user="everyone"),
        log,
    )
    assert generic.accepted is False
    assert USER_REASON in generic.reasons
    edward = score_proposal(
        _proposal(title="Founder only tool", daily_user="Edward Mercado"),
        log,
    )
    assert USER_REASON in edward.reasons
    unsold = score_proposal(
        _proposal(title="Needs a personal seller", sells_without_edward=False),
        log,
    )
    assert SELL_REASON in unsold.reasons
    wrong = score_proposal(_proposal(title="Mystery category", category="marketplace"), log)
    assert wrong.accepted is False
    assert CATEGORY_REASON in wrong.reasons
    assert set(CATEGORIES) == {"saas", "dev_tool", "integration_bridge"}


@pytest.mark.parametrize("category", CATEGORIES)
def test_each_category_can_be_accepted(tmp_path, category):
    queue = _queue(tmp_path)
    outcome = Loop(queue).propose(
        _proposal(title=f"{category} for evening invoice posting", category=category),
        owner="builder",
        acceptance_criteria=CRITERIA,
    )
    assert outcome["action"] == "accept"
    assert outcome["score"]["score"] == 3
    assert outcome["task"]["status"] == "todo"
    assert outcome["task"]["category"] == category
    assert outcome["task"]["owner_agent"] == "builder"
    assert queue.rejections.read() == []


def test_reject_decision_is_recorded_and_blocks_the_same_proposal(tmp_path):
    queue = _queue(tmp_path)
    added = Loop(queue).propose(
        _proposal(),
        owner="builder",
        acceptance_criteria=CRITERIA,
    )
    assert added["action"] == "accept"
    task_id = added["task"]["id"]
    loop = Loop(queue)
    loop.step(estimate="one private iteration")
    loop.step()
    loop.submit_for_review(task_id)
    rejected = loop.reject(task_id, "The gap is already covered by a ledger export.")
    assert rejected["status"] == "done"
    assert rejected["decision"] == "reject"
    assert queue.active() is None
    logged = queue.rejections.read()
    assert len(logged) == 1
    assert logged[0]["key"] == "ledger bridge for shop invoices"
    second = loop.propose(
        _proposal(gap_evidence="A longer note that would otherwise pass the gap check."),
        owner="research_lead",
        acceptance_criteria=CRITERIA,
    )
    assert second["action"] == "already_rejected"
    assert second["task"] is None
    assert len(queue.rejections.read()) == 1
    assert queue.find_by_title("Ledger bridge for shop invoices")["decision"] == "reject"
    assert loop.step()["action"] == "idle"


def test_blocked_task_resumes_to_todo_or_in_progress(tmp_path):
    queue = _queue(tmp_path)
    first = queue.add(
        title="Blocked private patch",
        owner_agent="builder",
        acceptance_criteria=CRITERIA,
        score=2,
        estimate="one private iteration",
    )
    second = queue.add(
        title="Other private patch",
        owner_agent="builder",
        acceptance_criteria=CRITERIA,
        score=1,
        estimate="one private iteration",
    )
    loop = Loop(queue)
    assert loop.step()["task"]["id"] == first["id"]
    loop.block(first["id"], "Waiting on a private input that is not here.")
    assert loop.step()["task"]["id"] == second["id"]
    with pytest.raises(ValueError, match="already open"):
        loop.resume(first["id"], to="in_progress")
    resumed = loop.resume(first["id"])
    assert resumed["status"] == "todo"
    assert resumed["blocked_reason"] is None
    assert loop.step()["action"] == "continue"
    assert loop.step()["task"]["id"] == second["id"]
    loop.submit_for_review(second["id"])
    loop.ship(second["id"])
    nxt = loop.step()
    assert nxt["action"] == "assign"
    assert nxt["task"]["id"] == first["id"]
    assert nxt["task"]["status"] == "in_progress"
    loop.block(first["id"], "Waiting on a private input that is not here.")
    assert queue.active() is None
    continued = loop.resume(first["id"], to="in_progress")
    assert continued["status"] == "in_progress"
    assert continued["blocked_reason"] is None
    assert loop.step()["action"] == "continue"
    assert loop.step()["task"]["id"] == first["id"]


def test_score_is_required_and_update_makes_a_task_schedulable(tmp_path):
    queue = _queue(tmp_path)
    with pytest.raises(ValueError, match="Score"):
        queue.add(
            title="No score yet",
            owner_agent="builder",
            acceptance_criteria=CRITERIA,
            score=None,
        )
    with closing(queue.connect()) as db, db:
        db.execute(
            """
            INSERT INTO tasks (
                id, title, owner_agent, principal, status, acceptance_criteria,
                artifact_links, estimate, score, score_detail, category, decision,
                decision_note, blocked_reason, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                "legacy",
                "Legacy unscored task",
                "builder",
                "wayalabs",
                "todo",
                CRITERIA,
                "[]",
                "one private iteration",
                None,
                None,
                None,
                None,
                None,
                None,
                "2026-01-01T00:00:00+00:00",
                "2026-01-01T00:00:00+00:00",
            ),
        )
    loop = Loop(queue)
    assert loop.step()["action"] == "idle"
    updated = loop.set_score("legacy", 3, {"source": "score"})
    assert updated["score"] == 3
    assert updated["score_detail"] == {"source": "score"}
    assigned = loop.step()
    assert assigned["action"] == "assign"
    assert assigned["task"]["id"] == "legacy"
    assert assigned["task"]["status"] == "in_progress"


def test_existing_parent_directory_mode_is_left_alone(tmp_path, monkeypatch):
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o755)
    TaskQueue(shared / "wayalabs.db", seed=False)
    assert shared.stat().st_mode & 0o777 == 0o755
    runtime = tmp_path / "fresh-runtime"
    monkeypatch.setenv("APP_RUNTIME_DIR", str(runtime))
    TaskQueue(seed=False)
    assert runtime.is_dir()
    assert runtime.stat().st_mode & 0o777 == 0o700


def test_loop_does_not_use_the_network(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Wayalabs loop must not use the network")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    session, loop = start(tmp_path / "wayalabs.db")
    assert session.scenario_kind == "wayalabs"
    assert loop.step()["action"] == "continue"
    outcome = loop.propose(
        _proposal(title="Networkless notes", genuine_gap=False, gap_evidence=""),
        owner="research_lead",
        acceptance_criteria=CRITERIA,
    )
    assert outcome["action"] == "reject"
    assert GAP_REASON in outcome["score"]["reasons"]
