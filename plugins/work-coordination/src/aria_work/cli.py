"""Local operator and demonstration entry point. No remote actions."""
import argparse
import asyncio
import json
import os
from pathlib import Path

from . import memory
from .snapshot import preview
from .store import Actor, Store, WorkError
from .subtasks import Subtasks


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    demo = sub.add_parser("demo", help="Replay the fixed offline synthetic example")
    demo.add_argument("--output", type=Path, required=True)
    for name in ("show", "review", "progress"):
        q = sub.add_parser(name)
        q.add_argument("--db", required=True, type=Path)
        q.add_argument("--workspace", required=True)
        q.add_argument("--task", required=True)
        if name == "review":
            q.add_argument("--operator", required=True)
            q.add_argument("--version", type=int, required=True)
            q.add_argument("--sha256", required=True)
            q.add_argument("--request-key", required=True)
            q.add_argument("--decision", choices=["approve", "request_changes"], required=True)
        if name == "progress":
            q.add_argument("--since-version", type=int, default=0)
    for name in ("snapshot-preview", "snapshot-import"):
        q = sub.add_parser(name, help="Select and review one piece of local external context")
        q.add_argument("--provider", choices=["chatgpt", "claude", "grok"], required=True)
        q.add_argument("--file", type=Path, required=True)
        q.add_argument("--title", required=True)
        q.add_argument("--workspace", required=True)
        q.add_argument("--brief", required=True)
        q.add_argument("--conversation-id")
        q.add_argument("--message-id")
        if name == "snapshot-import":
            q.add_argument("--db", type=Path, required=True)
            q.add_argument("--operator", required=True)
            q.add_argument("--request-key", required=True)
            q.add_argument("--sha256", required=True)
    for name in ("memory-preview", "memory-approve"):
        q = sub.add_parser(name, help="Preview or publish one task-bound handoff memory proposal")
        q.add_argument("--db", required=True, type=Path)
        q.add_argument("--workspace", required=True)
        q.add_argument("--file", required=True, type=Path)
        if name == "memory-preview":
            q.add_argument("--task", required=True)
        else:
            q.add_argument("--operator", required=True)
            q.add_argument("--request-key", required=True)
            q.add_argument("--sha256", required=True)
    for name in ("subtask-assign", "subtask-status", "subtask-list", "subtask-retry", "subtask-review"):
        q = sub.add_parser(name, help="Assign or manage a local task from an approved handoff")
        q.add_argument("--db", required=True, type=Path)
        q.add_argument("--workspace", required=True)
        q.add_argument("--operator", required=True)
        if name == "subtask-assign":
            q.add_argument("--parent", required=True)
            q.add_argument("--sha256", required=True)
            q.add_argument("--step", required=True, type=int)
            q.add_argument("--role", required=True, choices=["dot", "grok", "aria"])
            q.add_argument("--assignee", required=True)
            q.add_argument("--done-when", required=True)
            q.add_argument("--margin-input", type=Path, help="Require exact gross-margin reconciliation")
        elif name == "subtask-list":
            q.add_argument("--parent", required=True)
        else:
            q.add_argument("--task", required=True)
        if name not in {"subtask-status", "subtask-list"}:
            q.add_argument("--version", required=True, type=int)
            q.add_argument("--request-key", required=True)
        if name == "subtask-retry":
            q.add_argument("--reason", required=True)
        if name == "subtask-review":
            q.add_argument("--sha256", required=True)
    a = p.parse_args()
    try:
        if a.command == "demo":
            from .demo import run
            output = a.output.resolve()
            output.mkdir(mode=0o700, parents=True, exist_ok=False)
            task = asyncio.run(run(output))
            print(json.dumps({"task_id": task["id"], "status": task["status"], "directory": str(output)}))
        elif a.command in {"snapshot-preview", "snapshot-import"}:
            selected = preview(a.provider, a.title, a.brief, workspace=a.workspace, path=a.file,
                               conversation_id=a.conversation_id, message_id=a.message_id)
            if a.command == "snapshot-preview":
                print(json.dumps(selected, ensure_ascii=False, indent=2))
            else:
                # Reject before opening or creating a database on stale approval.
                from .snapshot import approve
                approve(selected, a.sha256)
                s = Store(a.db, Actor(a.workspace, a.operator, "operator"))
                task = s.import_snapshot(selected, a.sha256, a.request_key)
                print(json.dumps(s.progress(task["id"]), ensure_ascii=False, indent=2))
        elif a.command.startswith("subtask-"):
            if not a.db.is_file():
                raise WorkError("Local task database does not exist")
            tasks = Subtasks(Store(a.db, Actor(a.workspace, a.operator, "operator")))
            if a.command == "subtask-assign":
                result = tasks.assign(a.parent, a.version, a.sha256, a.step, a.role,
                                      a.assignee, a.done_when, a.request_key,
                                      None if a.margin_input is None else memory.read_candidate(a.margin_input))
            elif a.command == "subtask-retry":
                result = tasks.retry(a.task, a.version, a.request_key, a.reason)
            elif a.command == "subtask-review":
                result = tasks.review(a.task, a.version, a.request_key, a.sha256)
            elif a.command == "subtask-list":
                result = tasks.list_for_parent(a.parent)
            else:
                result = tasks.get(a.task)
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif a.command in {"memory-preview", "memory-approve"}:
            if not a.db.is_file():
                raise WorkError("Local task database does not exist")
            proposal = memory.read_candidate(a.file)
            if a.command == "memory-preview":
                from .reader import read_task
                result = memory.preview(a.workspace, read_task(a.db, a.workspace, a.task), proposal)
            else:
                memory.approved_body(a.workspace, proposal, a.sha256)
                store = Store(a.db, Actor(a.workspace, a.operator, "operator"))
                result = store.approve_memory(proposal, a.sha256, a.request_key)["handoff_memory"]
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            if not a.db.is_file():
                raise WorkError("Local task database does not exist")
            s = Store(a.db, Actor(a.workspace, getattr(a, "operator", "local-inspector"), "operator"))
            if a.command == "progress":
                result = s.progress(a.task, a.since_version)
            elif a.command == "show":
                result = s.get(a.task)
            else:
                result = s.review(a.task, a.version, a.request_key, a.sha256, a.decision)
            print(json.dumps(result, indent=2))
    except (WorkError, FileExistsError) as e:
        p.error(str(e))


if __name__ == "__main__":
    main()
