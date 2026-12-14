"""Offline three-client demo. Only the fixed, bundled fixture is executed."""
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta
import difflib
import json
import os
import subprocess
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

OLD = "def display_name(value):\n    return value.split('/')[-1]\n"
NEW = "def display_name(value):\n    return value.replace(chr(92), '/').split('/')[-1]\n"
TESTS = r'''
from launcher import display_name

cases = [
    ("POSIX path", "/local/bin/aria", "aria"),
    ("Windows path", r"C:\Tools\aria.exe", "aria.exe"),
]
for label, value, expected in cases:
    actual = display_name(value)
    print(f"{label}: {'PASS' if actual == expected else 'FAIL'}")
    if actual != expected:
        raise SystemExit(1)
'''


def test_fixture(output):
    results = []
    for name, text, expected in (("before", OLD, 1), ("after", NEW, 0)):
        folder = output / name
        folder.mkdir(mode=0o700)
        (folder / "launcher.py").write_text(text, encoding="utf-8")
        (folder / "check.py").write_text(TESTS, encoding="utf-8")
        proc = subprocess.run([sys.executable, "-B", "check.py"], cwd=folder, capture_output=True,
                              text=True, timeout=15, env={"PATH": os.defpath})
        if proc.returncode != expected:
            raise RuntimeError("Unexpected fixed fixture test result")
        results.append(name + ":\n" + proc.stdout.strip())
    patch = "".join(difflib.unified_diff(OLD.splitlines(keepends=True), NEW.splitlines(keepends=True),
                                         "a/launcher.py", "b/launcher.py"))
    return patch, "\n\n".join(results)


@asynccontextmanager
async def connect(db, role):
    params = StdioServerParameters(command=sys.executable, args=["-m", "aria_work.server"], env={
        "ARIA_WORK_DB": str(db), "ARIA_WORKSPACE": "demo", "ARIA_WORK_ROLE": role, "ARIA_WORK_ACTOR": role+"-fixture",
    })
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=18)) as session:
            await session.initialize()
            yield session


async def run(output):
    db = output / "tasks.sqlite3"
    async with AsyncExitStack() as stack:
        dot, grok, aria = [await stack.enter_async_context(connect(db, role)) for role in ("dot", "grok", "aria")]

        async def call(client, tool, **args):
            r = await client.call_tool(tool, args)
            payload = r.structuredContent or json.loads(r.content[0].text)
            if r.isError or not payload["ok"]:
                raise RuntimeError(f"{tool}: {payload.get('error','failed')}")
            return payload["task"]

        intake = {"intake_key": "demo-x-001", "title": "Windows launcher displays full path",
                  "brief": "Reproduce synthetic path display issue and prepare a patch for review only."}
        task = await call(dot, "work_create", **intake, request_key="dot-intake")
        duplicate = await call(grok, "work_create", **intake, request_key="grok-intake")
        if duplicate["id"] != task["id"]:
            raise RuntimeError("Duplicate task created")

        async def step(client, tool, key, **kwargs):
            nonlocal task
            task = await call(client, tool, task_id=task["id"], expected_version=task["version"],
                              request_key=key, **kwargs)

        await step(dot, "work_claim", "triage")
        await step(dot, "work_handoff", "handoff-research", note="Confirm the public complaint with a source link.")
        await step(grok, "work_claim", "research")
        await step(grok, "work_add_evidence", "evidence", url="https://example.test/mock-post/windows-1",
                   excerpt="SIMULATED POST: C:\\Tools\\aria.exe is shown instead of aria.exe.")
        await step(grok, "work_handoff", "handoff-draft", note="Source is a mock report. Reproduce with the local sample.")
        await step(aria, "work_claim", "draft")
        patch, checks = test_fixture(output)
        await step(aria, "work_submit_draft", "pending", target="Synthetic launcher fixture; no GitHub write",
                   draft=patch, checks=checks)
        snapshots = [await call(x, "work_get", task_id=task["id"]) for x in (dot, grok, aria)]
        if any(x != task for x in snapshots) or task["status"] != "pending_review":
            raise RuntimeError("Clients did not agree on the task state")
    (output / "task-card.json").write_text(json.dumps(task, indent=2, ensure_ascii=False)+"\n", encoding="utf-8")
    (output / "launcher.patch").write_text(patch, encoding="utf-8")
    (output / "fixture-tests.txt").write_text(checks+"\n", encoding="utf-8")
    steps = "\n".join(f"- v{e['version']} · {e['role']} · {e['action']}" for e in task["timeline"])
    (output / "task-card.md").write_text(
        f"# {task['title']}\n\n"
        "**Local demo · waiting for review · nothing sent outside Aria**\n\n"
        "These are simulated agents and a synthetic product report.\n\n"
        f"- Card: `{task['id']}`\n- Version: {task['version']}\n"
        f"- Draft SHA-256: `{task['draft']['sha256']}`\n"
        f"- Target: {task['draft']['target']}\n"
        "- Result: the Windows path display test fails before the sample patch and passes after it.\n\n"
        "## Handoff record\n\n" + steps + "\n", encoding="utf-8",
    )
    return task
