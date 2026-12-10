import asyncio
import json
import subprocess
import sys

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from aria_work import margin_gate
from aria_work.store import WorkError
from test_subtasks import assignment


def fixture(url):
    return {
        "source_url": url, "currency": "USD", "scale": "units",
        "periods": [{"period": "FY2025", "revenue": "1000", "cost_of_revenue": "650"},
                    {"period": "FY2026", "revenue": "1250", "cost_of_revenue": "750"}],
    }


GOOD = {"margins_pct": {"FY2025": "35", "FY2026": "40"}, "change_pp": "5"}


def test_exact_decimal_rounding_and_periods():
    data = fixture("https://example.test/margins")
    data["periods"] = [{"period": "before", "revenue": "3", "cost_of_revenue": "2"},
                       {"period": "after", "revenue": "3", "cost_of_revenue": "1"}]
    gate = margin_gate.normalize(data)
    results = {"margins_pct": {"before": "33.33", "after": "66.67"}, "change_pp": "33.33"}
    assert margin_gate.check(gate, results)["status"] == "passed"
    wrong = margin_gate.check(gate, {**results, "change_pp": "33.34"})
    assert wrong["mismatches"] == ["change_pp"]
    with pytest.raises(WorkError, match="exact declared periods"):
        margin_gate.check(gate, GOOD)


@pytest.mark.parametrize("amount", ["0", -1, "NaN", 1000.0, "1,000", "1e3"])
def test_nonpositive_or_ambiguous_amounts_fail_closed(amount):
    data = fixture("https://example.test/margins")
    data["periods"][0]["revenue"] = amount
    with pytest.raises(WorkError):
        margin_gate.normalize(data)


def test_bound_input_cannot_be_missing_from_result_or_replaced(tmp_path):
    _, tasks, args, url = assignment(tmp_path)
    with pytest.raises(WorkError, match="already be attached"):
        tasks.assign(*args, "unknown", fixture("https://example.test/other"))
    data = fixture(url)
    item = tasks.assign(*args, "assign", data)
    assert item["margin_gate"]["input_sha256"]
    changed = fixture(url)
    changed["periods"][1]["cost_of_revenue"] = "810"
    with pytest.raises(WorkError, match="already has"):
        tasks.assign(*args, "replace-input", changed)


def test_real_cli_mcp_wrong_value_blocks_review_and_correct_retry_can_progress(tmp_path):
    db, tasks, args, source = assignment(tmp_path)
    parent, version, h, step, role, assignee, criteria = args
    local = tmp_path / "approved-input.json"
    local.write_text(json.dumps(fixture(source)), encoding="utf-8")
    base = [sys.executable, "-m", "aria_work.cli"]
    operator = ["--db", str(db), "--workspace", "team-a", "--operator", "local-owner"]
    raw = subprocess.run([*base, "subtask-assign", *operator, "--parent", parent, "--version", str(version),
                          "--sha256", h, "--step", str(step), "--role", role, "--assignee", assignee,
                          "--done-when", criteria, "--request-key", "assign", "--margin-input", str(local)],
                         text=True, capture_output=True, check=True, timeout=20)
    item = json.loads(raw.stdout)
    # Edits to the local file after assignment do not affect the approved inputs.
    local.write_text(json.dumps({**fixture(source), "currency": "EUR"}), encoding="utf-8")

    async def agent():
        cfg = StdioServerParameters(command=sys.executable, args=["-m", "aria_work.server"], env={
            "ARIA_WORKSPACE": "team-a", "ARIA_WORK_DB": str(db), "ARIA_WORK_ACTOR": assignee, "ARIA_WORK_ROLE": role,
        })
        async with stdio_client(cfg) as (read, write):
            async with ClientSession(read, write) as s:
                await s.initialize()

                async def call(tool, **params):
                    r = await s.call_tool(tool, {"subtask_id": item["id"], **params})
                    assert not r.isError
                    return r.structuredContent or json.loads(r.content[0].text)

                a = (await call("work_subtask_claim", expected_version=item["version"], request_key="start"))["subtask"]
                payload = dict(expected_version=a["version"], outcome="completed", summary="Model narrative",
                               source_urls=[source])
                missing = await call("work_subtask_finish", request_key="missing", **payload)
                assert not missing["ok"] and "numeric_claims" in missing["error"]
                wrong = await call("work_subtask_finish", request_key="wrong", **payload,
                                   numeric_claims={"margins_pct": {"FY2025": "35", "FY2026": "36"}, "change_pp": "1"})
                failed = wrong["subtask"]
                assert failed["status"] == "failed" and failed["result"] is None
                assert failed["numeric_check"]["mismatches"] == ["FY2026", "change_pp"]
                with pytest.raises(WorkError, match="not pending review"):
                    tasks.review(item["id"], failed["version"], "skip-verification", "0" * 64)
                queued = tasks.retry(item["id"], failed["version"], "retry", "Recalculate without model arithmetic")
                b = (await call("work_subtask_claim", expected_version=queued["version"], request_key="start2"))["subtask"]
                payload["expected_version"] = b["version"]
                final = (await call("work_subtask_finish", request_key="correct", **payload, numeric_claims=GOOD))["subtask"]
                return final

    final = asyncio.run(agent())
    assert final["status"] == "result_pending_review"
    assert final["margin_gate"]["input"]["currency"] == "USD"
    receipt = final["result"]["numeric_check"]
    assert receipt["margins_pct"] == {"FY2025": "35.00", "FY2026": "40.00"}
    assert receipt["change_pp"] == "5.00"
    assert receipt["scope"] == "arithmetic_only_not_source_verified"
    assert receipt["input_sha256"] == item["margin_gate"]["input_sha256"]
    assert final["result"]["summary_trust"] == "agent_narrative_not_verified"
    accepted = tasks.review(item["id"], final["version"], "human", final["result"]["sha256"])
    assert accepted["status"] == "reviewed_local" and not accepted["result"]["verified"]
