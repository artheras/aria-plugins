import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import subprocess
import sys

import pytest

from aria_work.memory import preview
from aria_work.store import Actor, Store, WorkError
from aria_work.subtasks import Subtasks
from test_memory import reviewed


def assignment(tmp_path):
    db, card, operator, candidate = reviewed(tmp_path)
    proposal = preview("team-a", card, candidate)
    published = operator.approve_memory(proposal, proposal["sha256"], "publish-memory")
    tasks = Subtasks(operator)
    args = (card["id"], published["version"], proposal["sha256"], 1, "aria", "aria-fixture", "Recheck source figures")
    return db, tasks, args, card["evidence"][0]["url"]


def test_dedup_restart_stale_attempt_and_human_review(tmp_path):
    db, tasks, args, source = assignment(tmp_path)
    one = tasks.assign(*args, "assign")
    assert one == tasks.assign(*args, "duplicate")
    with pytest.raises(WorkError, match="already has"):
        tasks.assign(*args[:-1], "Different completion criteria", "conflict")
    with pytest.raises(WorkError, match="not in the reviewed"):
        tasks.assign(*args[:3], 2, *args[4:], "invalid-step")
    with pytest.raises(WorkError, match="not found"):
        Subtasks(Store(db, Actor("team-a", "imposter", "aria"))).get(one["id"])
    with pytest.raises(WorkError, match="not found"):
        Subtasks(Store(db, Actor("other", "aria-fixture", "aria"))).get(one["id"])

    agent = Subtasks(Store(db, Actor("team-a", "aria-fixture", "aria")))
    first = agent.claim(one["id"], 1, "claim1")
    queued = tasks.retry(one["id"], first["version"], "restart", "Worker interrupted; no external action was started")
    second = agent.claim(one["id"], queued["version"], "claim2")
    assert second["attempt"] == 2
    with pytest.raises(WorkError, match="version changed"):
        agent.finish(one["id"], first["version"], "stale", "completed", "Old run output", [source])
    with pytest.raises(WorkError, match="outside"):
        agent.finish(one["id"], second["version"], "bad-url", "completed", "Bad source", ["https://example.test/not-attached"])
    args2 = (one["id"], second["version"], "publish2", "completed", "Recomputed synthetic result", [source])
    done = agent.finish(*args2)
    assert agent.finish(*args2) == done and done["status"] == "result_pending_review"
    assert tasks.list_for_parent(one["parent_id"]) == [{**done, "source_current": True}]
    with pytest.raises(WorkError, match="hash changed"):
        tasks.review(one["id"], done["version"], "wrong", "0" * 64)
    last = tasks.review(one["id"], done["version"], "human", done["result"]["sha256"])
    assert last["status"] == "reviewed_local" and last["result"]["verified"] is False


def test_concurrent_assignment_is_unique(tmp_path):
    _, tasks, args, _ = assignment(tmp_path)
    with ThreadPoolExecutor() as pool:
        copies = list(pool.map(lambda index: tasks.assign(*args, f"request-{index}"), range(8)))
    assert len({x["id"] for x in copies}) == 1


def test_new_parent_memory_prevents_stale_completion(tmp_path):
    _, tasks, args, source = assignment(tmp_path)
    child = tasks.assign(*args, "assign")
    agent = Subtasks(Store(tasks.store.path, Actor("team-a", "aria-fixture", "aria")))
    active = agent.claim(child["id"], 1, "claim")
    current = tasks.store.get(child["parent_id"])
    proposal = preview("team-a", current, {
        "conclusions": ["New reviewed scope"], "evidence": [],
        "next_steps": ["Recheck a later synthetic period."],
    })
    tasks.store.approve_memory(proposal, proposal["sha256"], "new-memory")
    assert tasks.get(child["id"])["source_current"] is False
    assert not tasks.list_for_parent(child["parent_id"])[0]["source_current"]
    with pytest.raises(WorkError, match="handoff changed"):
        agent.finish(child["id"], active["version"], "stale", "completed", "Results from old source", [source])


def test_cli_assignment_mcp_worker_and_parent_delivery(tmp_path):
    from datetime import timedelta
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    db, tasks, args, source = assignment(tmp_path)
    parent, version, h, step, role, assignee, criteria = args
    common = [sys.executable, "-m", "aria_work.cli"]
    operator = ["--db", str(db), "--workspace", "team-a", "--operator", "local-owner"]
    assigned = subprocess.run([*common, "subtask-assign", *operator, "--parent", parent,
                               "--version", str(version), "--sha256", h, "--step", str(step),
                               "--role", role, "--assignee", assignee, "--done-when", criteria, "--request-key", "assign-cli"],
                              text=True, capture_output=True, check=True, timeout=20)
    item = json.loads(assigned.stdout)

    async def agent():
        cfg = StdioServerParameters(command=sys.executable, args=["-m", "aria_work.server"], env={
            "ARIA_WORKSPACE": "team-a", "ARIA_WORK_DB": str(db), "ARIA_WORK_ACTOR": assignee, "ARIA_WORK_ROLE": role,
        })
        async with stdio_client(cfg) as (read, write):
            async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=15)) as s:
                await s.initialize()
                names = [t.name for t in (await s.list_tools()).tools]
                assert not any("subtask_assign" in t or "subtask_retry" in t or "subtask_review" in t for t in names)

                async def call(tool, args):
                    reply = await s.call_tool(tool, args)
                    out = reply.structuredContent or json.loads(reply.content[0].text)
                    assert not reply.isError and out["ok"]
                    return out["subtask"]

                active = await call("work_subtask_claim", {"subtask_id": item["id"], "expected_version": 1, "request_key": "mcp-claim"})
                await call("work_subtask_finish", {"subtask_id": item["id"], "expected_version": active["version"],
                           "request_key": "mcp-result", "outcome": "completed", "summary": "Synthetic test result", "source_urls": [source]})

    asyncio.run(agent())
    listing = subprocess.run([*common, "subtask-list", *operator, "--parent", parent],
                             text=True, capture_output=True, check=True, timeout=20)
    result, = json.loads(listing.stdout)
    assert result["status"] == "result_pending_review" and result["result"]["verified"] is False
    assert result["result"]["summary"] == "Synthetic test result"
