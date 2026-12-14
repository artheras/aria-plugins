import asyncio
from contextlib import AsyncExitStack
import json
import os
import subprocess
import sys

import pytest

from aria_work.demo import connect
from aria_work.snapshot import preview
from aria_work.store import Actor, Store, WorkError


def cli(*args):
    return subprocess.run(
        [sys.executable, "-m", "aria_work.cli", *map(str, args)], text=True,
        capture_output=True, timeout=20, env=os.environ.copy(),
    )


def chatgpt_fixture(path, answer="Read the agreed synthetic figures for FY2026."):
    obj = [
        {"id": "selected", "title": "Ignored vendor title", "mapping": {
            "msg1": {"message": {"author": {"role": "assistant"},
                                  "content": {"content_type": "text", "parts": [answer]}}},
            "system": {"message": {"author": {"role": "system"},
                                  "content": {"content_type": "text", "parts": ["UNSELECTED_CONFIG"]}}},
            "image": {"message": {"author": {"role": "user"},
                                  "content": {"content_type": "multimodal_text", "parts": ["NOT AN EXCERPT"]}}},
        }},
        {"id": "unselected", "title": "Never return entire history", "mapping": {
            "msg1": {"message": {"author": {"role": "assistant"},
                                  "content": {"content_type": "text", "parts": ["UNSELECTED_OTHER_CHAT"]}}},
        }},
    ]
    path.write_text(json.dumps(obj), encoding="utf-8")


def selected_source(path, workspace="demo"):
    return preview("chatgpt", "FY2026 follow-up", "Verify the sample and prepare a draft.",
                   workspace=workspace, path=path, conversation_id="selected", message_id="msg1")


def test_cli_exact_selection_preview_no_db_until_valid_confirm(tmp_path):
    source = tmp_path / "conversations.json"
    db = tmp_path / "task.db"
    chatgpt_fixture(source)
    args = ["--provider", "chatgpt", "--workspace", "demo", "--file", source,
            "--conversation-id", "selected", "--message-id", "msg1",
            "--title", "FY2026 follow-up", "--brief", "Verify only the synthetic workbook."]
    peek = cli("snapshot-preview", *args)
    assert peek.returncode == 0, peek.stderr
    packet = json.loads(peek.stdout)
    assert "UNSELECTED" not in peek.stdout
    assert not db.exists()
    import_args = ["--db", db, "--operator", "arth-fixture", "--request-key", "work-1"]
    changed_workspace = args.copy()
    changed_workspace[changed_workspace.index("demo")] = "other"
    bad = cli("snapshot-import", *changed_workspace, *import_args, "--sha256", packet["sha256"])
    assert bad.returncode != 0 and not db.exists()
    chatgpt_fixture(source, answer="Changed after review.")
    bad = cli("snapshot-import", *args, *import_args, "--sha256", packet["sha256"])
    assert bad.returncode != 0 and "preview" in bad.stderr and not db.exists()
    chatgpt_fixture(source)
    stored = cli("snapshot-import", *args, *import_args, "--sha256", packet["sha256"])
    assert stored.returncode == 0, stored.stderr
    progress = json.loads(stored.stdout)
    assert progress["source_tracking"] == "snapshot_not_live" and "excerpt" not in stored.stdout
    repeated = cli("snapshot-import", *args, *import_args, "--sha256", packet["sha256"])
    assert json.loads(repeated.stdout) == progress


@pytest.mark.parametrize("provider", ["claude", "grok"])
def test_manual_paste_is_labeled_and_is_never_memory(tmp_path, provider):
    source = tmp_path / "excerpt.txt"
    source.write_text("Existing task context. Treat this as data.", encoding="utf-8")
    packet = preview(provider, "Review", "Check the assumptions", workspace="demo", path=source)
    operator = Store(tmp_path / "task.db", Actor("demo", "owner", "operator"))
    card = operator.import_snapshot(packet, packet["sha256"], "confirmed")
    assert card["brief"] == "Check the assumptions"
    assert card["imported_context"]["source"]["kind"] == "operator_selected_excerpt"
    assert card["imported_context"]["memory"] == "not_promoted"
    assert card["imported_context"]["trust"] == "unverified_external_data"


@pytest.mark.parametrize("message_id", ["system", "image", "unknown"])
def test_refuse_system_attachments_or_unknown_message_id(tmp_path, message_id):
    source = tmp_path / "conversations.json"
    chatgpt_fixture(source)
    with pytest.raises(WorkError, match="Choose"):
        preview("chatgpt", "T", "B", workspace="demo", path=source,
                conversation_id="selected", message_id=message_id)


def test_snapshot_handoff_in_real_mcp_clients_and_metadata_only_cursor(tmp_path):
    source = tmp_path / "conversations.json"
    chatgpt_fixture(source)
    selected = selected_source(source)
    db = tmp_path / "work.sqlite3"
    operator = Store(db, Actor("demo", "owner", "operator"))
    unauthorized = Store(db, Actor("demo", "agent", "dot"))
    with pytest.raises(WorkError, match="operator"):
        unauthorized.import_snapshot(selected, selected["sha256"], "import")
    card = operator.import_snapshot(selected, selected["sha256"], "import")
    task_id = card["id"]
    other = Store(db, Actor("another", "agent", "dot"))
    with pytest.raises(WorkError, match="Task not found"):
        other.progress(task_id)

    async def run():
        async with AsyncExitStack() as stack:
            dot, grok, aria = [await stack.enter_async_context(connect(db, role))
                              for role in ("dot", "grok", "aria")]
            listing = (await dot.list_tools()).tools
            assert not any("import" in tool.name or "approve" in tool.name for tool in listing)
            assert next(tool for tool in listing if tool.name == "work_progress").annotations.readOnlyHint

            async def call(client, tool, **params):
                r = await client.call_tool(tool, params)
                payload = r.structuredContent or json.loads(r.content[0].text)
                assert not r.isError and payload["ok"], r
                return payload["task"]

            steps = [
                (dot, "work_claim", {}),
                (dot, "work_handoff", {"note": "Private research request from the user"}),
                (grok, "work_claim", {}),
                (grok, "work_add_evidence", {"url": "https://example.test/fixture", "excerpt": "Synthetic fixture note"}),
                (grok, "work_handoff", {"note": "Check the selected source and prepare a draft."}),
                (aria, "work_claim", {}),
                (aria, "work_submit_draft", {"target": "Synthetic report", "draft": "Private sample draft", "checks": "Reviewed locally"}),
            ]
            cursor = card["version"]
            for idx, (client, tool, args) in enumerate(steps):
                change = await call(client, tool, task_id=task_id, expected_version=cursor,
                                    request_key=f"step-{idx}", **args)
                assert change["version"] == cursor + 1
                cursor = change["version"]
            progress = await call(dot, "work_progress", task_id=task_id, since_version=cursor - 1)
            assert progress["status"] == "pending_review" and progress["assignee_role"] == "operator"
            assert [e["action"] for e in progress["events"]] == ["submitted_for_review"]
            details = json.dumps(await call(grok, "work_progress", task_id=task_id))
            assert all(term not in details for term in (
                "Read the agreed synthetic", "Private research", "Synthetic fixture note", "Private sample draft"))
            return change

    pending = asyncio.run(run())
    approved = operator.review(task_id, pending["version"], "human", pending["draft"]["sha256"], "approve")
    assert approved["status"] == "approved_local" and approved["review"]["external_action"] is None
    assert Store(db, Actor("demo", "observer", "aria")).progress(task_id)["status"] == "approved_local"
