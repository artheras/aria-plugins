import asyncio
import json
import sys

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from aria_work import memory
from aria_work.reader import read_task, selected_context
from aria_work.store import Actor, Store, WorkError
from test_work import pending


def reviewed(tmp_path):
    db = tmp_path / "state.db"
    card, (_, _, _, operator) = pending(db)
    card = operator.review(card["id"], card["version"], "approve-draft",
                           card["draft"]["sha256"], "approve")
    candidate = {
        "conclusions": ["Synthetic work was reviewed."],
        "evidence": [{"url": card["evidence"][0]["url"], "note": "Use the attached test reference."}],
        "next_steps": ["Recheck the result before sharing."],
    }
    return db, card, operator, candidate


def test_handoff_memory_requires_the_current_task_approval(tmp_path):
    db, card, operator, candidate = reviewed(tmp_path)
    proposal = memory.preview("team-a", card, candidate)
    learner = Store(db, Actor("team-a", "researcher", "grok"))
    with pytest.raises(WorkError, match="operator"):
        learner.approve_memory(proposal, proposal["sha256"], "not-human")
    assert selected_context(learner.get(card["id"]))["approved_handoff_memory"] is None
    wrong = Store(db, Actor("team-b", "other-operator", "operator"))
    with pytest.raises(WorkError, match="different workspace"):
        wrong.approve_memory(proposal, proposal["sha256"], "cross")

    tampered = {**proposal, "candidate": {**candidate, "next_steps": ["Changed since preview"]}}
    with pytest.raises(WorkError, match="changed"):
        operator.approve_memory(tampered, proposal["sha256"], "tampered")
    approved = operator.approve_memory(proposal, proposal["sha256"], "review-v1")
    assert operator.approve_memory(proposal, proposal["sha256"], "review-v1") == approved
    assert approved["handoff_memory"]["published_version"] == approved["version"]
    assert approved["handoff_memory"]["verified"] is False
    with pytest.raises(WorkError, match="version changed"):
        operator.approve_memory(proposal, proposal["sha256"], "stale")
    assert selected_context({**approved, "version": approved["version"] + 1})["approved_handoff_memory"] is None


def test_memory_only_from_attached_evidence_after_review_and_bounded_json(tmp_path):
    db = tmp_path / "db"
    card, _ = pending(db)
    with pytest.raises(WorkError, match="Review the task"):
        memory.preview("team-a", card, {})
    db, card, operator, candidate = reviewed(tmp_path)
    bad = {**candidate, "evidence": [{"url": "https://example.test/not-in-task", "note": "Made up"}]}
    with pytest.raises(WorkError, match="not attached"):
        memory.preview("team-a", card, bad)
    too_large = tmp_path / "oversize.json"
    too_large.write_bytes(b" " * (memory.MAX_JSON + 1))
    with pytest.raises(WorkError, match="exceeds"):
        memory.read_candidate(too_large)


def test_real_single_task_stdio_does_not_expose_other_data_or_mutations(tmp_path):
    db, card, operator, candidate = reviewed(tmp_path)
    no = tmp_path / "no-such.db"
    with pytest.raises(WorkError, match="storage unavailable"):
        read_task(no, "team-a", card["id"])
    assert not no.exists()
    with pytest.raises(WorkError, match="not found"):
        read_task(db, "team-b", card["id"])
    args = {"ARIA_WORKSPACE": "team-a", "ARIA_WORK_TASK": card["id"], "ARIA_WORK_DB": str(db)}

    async def inspect():
        cfg = StdioServerParameters(command=sys.executable, args=["-m", "aria_work.reader"], env=args)
        async with stdio_client(cfg) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = (await session.list_tools()).tools
                assert [tool.name for tool in tools] == ["work_selected_context"]
                assert tools[0].annotations.readOnlyHint
                response = await session.call_tool("work_selected_context", {})
                payload = response.structuredContent or json.loads(response.content[0].text)
                assert not response.isError and payload["ok"]
                wire = json.dumps(payload)
                assert "Proposed version 1" not in wire and "Mock feedback" not in wire
                assert "handoff note" not in wire and "timeline" not in payload["task"]
                return payload["task"]

    before = asyncio.run(inspect())
    assert before["approved_handoff_memory"] is None
    proposal = memory.preview("team-a", card, candidate)
    operator.approve_memory(proposal, proposal["sha256"], "approve-memory")
    latest = asyncio.run(inspect())
    assert latest["approved_handoff_memory"]["conclusions"] == candidate["conclusions"]
    assert latest["task_version"] == before["task_version"] + 1
    assert operator.progress(card["id"], before["task_version"])["events"][0]["action"] == "memory_approved"


def test_operator_cli_preview_does_not_publish_and_approval_binds_hash(tmp_path):
    import subprocess

    db, card, operator, candidate = reviewed(tmp_path)
    draft = tmp_path / "draft.json"
    draft.write_text(json.dumps(candidate), encoding="utf-8")
    base = [sys.executable, "-m", "aria_work.cli"]
    shared = ["--db", str(db), "--workspace", "team-a"]
    prepared = subprocess.run([*base, "memory-preview", *shared, "--task", card["id"],
                               "--file", str(draft)], capture_output=True, text=True, timeout=15, check=True)
    assert "handoff_memory" not in operator.get(card["id"])
    proposal = tmp_path / "preview.json"
    proposal.write_text(prepared.stdout, encoding="utf-8")
    review = [*base, "memory-approve", *shared, "--file", str(proposal),
              "--operator", "local-human", "--request-key", "confirm"]
    rejected = subprocess.run([*review, "--sha256", "0" * 64],
                              capture_output=True, text=True, timeout=15)
    assert rejected.returncode != 0 and "hash not confirmed" in rejected.stderr
    assert "handoff_memory" not in operator.get(card["id"])
    approved = subprocess.run([*review, "--sha256", json.loads(prepared.stdout)["sha256"]],
                              capture_output=True, text=True, timeout=15, check=True)
    assert json.loads(approved.stdout)["conclusions"] == candidate["conclusions"]
