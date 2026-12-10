"""Version-bound proposals for explicit, operator-reviewed handoff memory."""
import json
from pathlib import Path

from .store import WorkError, content, digest, reference

SCHEMA = "aria.work.handoff-memory.v1"
MAX_JSON = 24 * 1024


def read_candidate(path):
    try:
        source = Path(path)
        if not source.is_file():
            raise WorkError("Select a local JSON file")
        with source.open("rb") as f:
            value = f.read(MAX_JSON + 1)
        if len(value) > MAX_JSON:
            raise WorkError("Memory JSON exceeds 24 KiB")
        return json.loads(value)
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        raise WorkError("Select a readable UTF-8 memory JSON file") from None


def _lines(values, label, *, required=False):
    if not isinstance(values, list) or len(values) > 6 or (required and not values):
        raise WorkError(f"{label} requires {'1–6' if required else '0–6'} text entries")
    return [content(value, 500, label) for value in values]


def preview(workspace, card, candidate):
    if card["status"] != "approved_local":
        raise WorkError("Review the task draft before proposing reusable memory")
    if not isinstance(candidate, dict) or set(candidate) != {"conclusions", "evidence", "next_steps"}:
        raise WorkError("Use only conclusions, evidence and next_steps")
    sources = {entry["url"] for entry in card["evidence"]}
    entries = candidate["evidence"]
    if not isinstance(entries, list) or len(entries) > 6:
        raise WorkError("evidence requires 0–6 references")
    evidence = []
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"url", "note"} or not isinstance(entry["url"], str):
            raise WorkError("Use evidence entries with only url and note")
        url = reference(entry["url"])
        if url not in sources:
            raise WorkError("Evidence reference is not attached to the task")
        if any(value["url"] == url for value in evidence):
            raise WorkError("Use each evidence reference once")
        evidence.append({"url": url, "note": content(entry["note"], 500, "evidence note")})
    proposal = {
        "schema": SCHEMA, "workspace": workspace, "task_id": card["id"], "task_version": card["version"],
        "candidate": {"conclusions": _lines(candidate["conclusions"], "conclusions", required=True),
                      "evidence": evidence, "next_steps": _lines(candidate["next_steps"], "next_steps")},
    }
    return {**proposal, "sha256": digest(proposal)}


def approved_body(workspace, proposal, approved_hash):
    fields = {"schema", "workspace", "task_id", "task_version", "candidate", "sha256"}
    if not isinstance(proposal, dict) or set(proposal) != fields or proposal["schema"] != SCHEMA:
        raise WorkError("Select an Aria memory preview JSON file")
    if proposal["workspace"] != workspace:
        raise WorkError("Memory preview is for a different workspace")
    body = {key: value for key, value in proposal.items() if key != "sha256"}
    if proposal["sha256"] != approved_hash or digest(body) != approved_hash:
        raise WorkError("Memory preview changed or hash not confirmed")
    return body
