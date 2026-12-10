from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys

import pytest

from aria_work.store import Actor, Store, WorkError


def stores(db, ws="team-a"):
    return [Store(db, Actor(ws, f"{r}-fixture", r)) for r in ("dot", "grok", "aria", "operator")]


def pending(db):
    dot, grok, aria, operator = stores(db)
    card = dot.create("x-01", "Review launch behavior", "A synthetic intake", "create")
    i = card["id"]
    card = dot.claim(i, card["version"], "triage")
    card = dot.handoff(i, card["version"], "handoff-1", "Research this.")
    card = grok.claim(i, card["version"], "research")
    card = grok.add_evidence(i, card["version"], "source", "https://example.test/post/1", "Mock feedback")
    card = grok.handoff(i, card["version"], "handoff-2", "Verified link shape only.")
    card = aria.claim(i, card["version"], "draft")
    card = aria.submit(i, card["version"], "submit", "fixture repo", "Proposed version 1", "tests: pass")
    return card, (dot, grok, aria, operator)


def test_shared_card_across_roles_and_reopen(tmp_path):
    db = tmp_path / "state"
    card, actors = pending(db)
    same = Store(db, Actor("team-a", "new-host", "dot")).get(card["id"])
    assert all(x.get(card["id"]) == card for x in actors)
    assert same["status"] == "pending_review"
    assert same["evidence"][0]["trust"] == "unverified_external_data"
    assert [e["action"] for e in same["timeline"]] == [
        "created", "claimed", "handed_off", "claimed", "evidence_added", "handed_off", "claimed", "submitted_for_review",
    ]


def test_cross_channel_dedup_and_request_key_conflict(tmp_path):
    dot, grok, *_ = stores(tmp_path / "state")
    with ThreadPoolExecutor() as pool:
        a, b = [f.result() for f in [pool.submit(x.create, "same", "Same title", "Same brief", "call")
                                     for x in (dot, grok)]]
    assert a == b
    assert dot.create("same", "Same title", "Same brief", "call") == a
    with pytest.raises(WorkError, match="request_key"):
        dot.create("other", "Other title", "Other brief", "call")
    with pytest.raises(WorkError, match="different task"):
        grok.create("same", "Other title", "Other brief", "other-call")


def test_claim_is_atomic_and_requires_actor_not_just_role(tmp_path):
    db = tmp_path / "state"
    owner = Store(db, Actor("team-a", "dot-1", "dot"))
    other = Store(db, Actor("team-a", "dot-2", "dot"))
    task = owner.create("ticket", "T", "B", "create")
    def race(x):
        try:
            return x.claim(task["id"], task["version"], "claim")
        except WorkError:
            return None
    with ThreadPoolExecutor() as pool:
        winners = [x for x in pool.map(race, (owner, other)) if x]
    assert len(winners) == 1
    t = winners[0]
    loser = other if t["claimed_by"] == owner.actor.name else owner
    with pytest.raises(WorkError, match="does not hold"):
        loser.handoff(t["id"], t["version"], "handoff", "cannot move")


def test_workspace_boundary_and_role_enforcement(tmp_path):
    db = tmp_path / "state"
    card, (dot, grok, aria, operator) = pending(db)
    outsider = stores(db, "team-b")[0]
    with pytest.raises(WorkError, match="not found"):
        outsider.get(card["id"])
    with pytest.raises(WorkError, match="not found"):
        outsider.claim(card["id"], card["version"], "cross")
    with pytest.raises(WorkError, match="operator"):
        dot.review(card["id"], card["version"], "review", card["draft"]["sha256"], "approve")
    with pytest.raises(WorkError, match="not assigned"):
        grok.handoff(card["id"], card["version"], "approve-from-research", "cannot move")


def test_version_and_digest_must_both_match_after_revisions(tmp_path):
    db = tmp_path / "state"
    card, (_, _, aria, operator) = pending(db)
    i, v, sha = card["id"], card["version"], card["draft"]["sha256"]
    with pytest.raises(WorkError, match="target changed"):
        operator.review(i, v, "bad", "0"*64, "approve")
    response = operator.review(i, v, "edit", sha, "request_changes")
    assert response["review"]["reviewed_version"] == v
    assert response["status"] == "prepare_draft"
    card = aria.claim(i, response["version"], "redraft")
    card = aria.submit(i, card["version"], "v2", "fixture repo", "Version 2", "tests: pass")
    with pytest.raises(WorkError, match="version changed"):
        operator.review(i, v, "stale", sha, "approve")
    with pytest.raises(WorkError, match="target changed"):
        operator.review(i, card["version"], "old-hash", sha, "approve")
    params = (i, card["version"], "yes", card["draft"]["sha256"], "approve")
    accepted = operator.review(*params)
    assert accepted == operator.review(*params)
    assert accepted["status"] == "approved_local" and accepted["review"]["external_action"] is None
    assert accepted["draft"]["sha256"] != sha


@pytest.mark.parametrize("url", ["file:///tmp/private", "https://name:password@example.test/post",
                                 "https://example.test/post?token=placeholder", "https://example.test/post#suffix"])
def test_evidence_requires_plain_https_permalink(tmp_path, url):
    db = tmp_path / "state"
    dot, grok, *_ = stores(db)
    c = dot.create("x", "T", "B", "create")
    c = dot.claim(c["id"], c["version"], "claim")
    c = dot.handoff(c["id"], c["version"], "pass", "For simulated review")
    c = grok.claim(c["id"], c["version"], "research")
    with pytest.raises(WorkError, match="HTTPS permalink"):
        grok.add_evidence(c["id"], c["version"], "source", url, "test")
    assert grok.get(c["id"]) == c
    with pytest.raises(WorkError, match="requires at least one"):
        grok.handoff(c["id"], c["version"], "no-source", "cannot advance")


def test_real_stdio_three_client_demo_and_human_cli(tmp_path):
    output = tmp_path / "replay"
    base = [sys.executable, "-m", "aria_work.cli"]
    subprocess.run([*base, "demo", "--output", str(output)], timeout=35, check=True, capture_output=True)
    card = json.loads((output/"task-card.json").read_text())
    assert card["status"] == "pending_review"
    assert "Windows path: FAIL" in card["draft"]["checks"] and "Windows path: PASS" in card["draft"]["checks"]
    assert "unverified_external_data" in (output/"task-card.json").read_text()
    assert (output/"task-card.md").is_file()
    args = ["--db", str(output/"tasks.sqlite3"), "--workspace", "demo", "--task", card["id"]]
    cmd = [*base, "review", *args, "--operator", "human-fixture", "--version", str(card["version"]),
           "--sha256", card["draft"]["sha256"], "--decision", "approve", "--request-key", "review-demo"]
    done = subprocess.run(cmd, timeout=10, check=True, capture_output=True)
    assert json.loads(done.stdout)["status"] == "approved_local"
    assert subprocess.run([*base,"demo","--output",str(output)], timeout=10, capture_output=True).returncode != 0


def test_model_server_does_not_advertise_review_or_remote_execution(tmp_path):
    import asyncio
    from aria_work.server import create_server
    dot, *_ = stores(tmp_path / "state")
    tools = asyncio.run(create_server(dot).list_tools())
    assert {t.name for t in tools} == {"work_create", "work_get", "work_progress", "work_claim", "work_add_evidence",
                                        "work_handoff", "work_submit_draft",
                                       "work_subtask_get", "work_subtask_claim", "work_subtask_finish"}
    assert all(not t.annotations.openWorldHint for t in tools)
    assert all(t.annotations.readOnlyHint is (t.name in {"work_get", "work_progress", "work_subtask_get"}) for t in tools)
