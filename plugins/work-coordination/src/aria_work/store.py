"""SQLite task cards. Actor identity is supplied by the trusted local host."""
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3
from urllib.parse import urlsplit
from uuid import uuid4

STAGES = {"dot": "triage", "grok": "research", "aria": "prepare_draft"}
ROLES = {*STAGES, "operator"}
ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,87}")
TASK_ID = re.compile(r"[a-f0-9]{32}")


class WorkError(ValueError):
    pass


def identifier(value, label):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise WorkError(f"Invalid {label}")
    return value


def content(value, limit, label):
    if not isinstance(value, str) or not value.strip() or len(value.encode("utf-8")) > limit:
        raise WorkError(f"{label} must contain 1–{limit} UTF-8 bytes")
    return value.strip()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def reference(value):
    try:
        u = urlsplit(value)
        valid = u.scheme == "https" and u.hostname and not (u.username or u.password or u.query or u.fragment)
    except ValueError:
        valid = False
    if not valid or len(value) > 512 or any(x.isspace() for x in value):
        raise WorkError("Use an HTTPS permalink without credentials, query parameters or fragments")
    return value


@dataclass(frozen=True)
class Actor:
    workspace: str
    name: str
    role: str

    def __post_init__(self):
        identifier(self.workspace, "workspace")
        identifier(self.name, "actor")
        if self.role not in ROLES:
            raise WorkError("Unknown actor role")


SQL = """
CREATE TABLE IF NOT EXISTS cards(
  workspace TEXT NOT NULL, id TEXT NOT NULL, intake TEXT NOT NULL,
  brief_hash TEXT NOT NULL, state TEXT NOT NULL,
  PRIMARY KEY(workspace,id), UNIQUE(workspace,intake)
);
CREATE TABLE IF NOT EXISTS requests(
  workspace TEXT NOT NULL, actor TEXT NOT NULL, role TEXT NOT NULL,
  request_key TEXT NOT NULL, operation_hash TEXT NOT NULL, result TEXT NOT NULL,
  PRIMARY KEY(workspace,actor,role,request_key)
);
"""


class Store:
    def __init__(self, path, actor: Actor):
        self.path = path
        self.actor = actor
        with closing(self.connect()) as c:
            c.executescript(SQL)

    def connect(self):
        return sqlite3.connect(self.path, timeout=8, isolation_level=None)

    @property
    def ws(self):
        return self.actor.workspace

    def get(self, task_id):
        if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
            raise WorkError("Task not found")
        with closing(self.connect()) as c:
            return self._get(c, task_id)

    def _get(self, c, task_id):
        row = c.execute("SELECT state FROM cards WHERE workspace=? AND id=?", (self.ws, task_id)).fetchone()
        if row is None:
            raise WorkError("Task not found")
        return json.loads(row[0])

    def _mutation(self, request_key, operation, payload, action):
        key = (self.ws, self.actor.name, self.actor.role, identifier(request_key, "request_key"))
        fingerprint = digest([operation, payload])
        with closing(self.connect()) as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT operation_hash,result FROM requests WHERE workspace=? AND actor=? "
                            "AND role=? AND request_key=?", key).fetchone()
            if row:
                if row[0] != fingerprint:
                    raise WorkError("request_key was already used with different inputs")
                return json.loads(row[1])
            out = action(c)
            c.execute("INSERT INTO requests VALUES(?,?,?,?,?,?)", (*key, fingerprint, canonical(out)))
            c.commit()
            return out

    def _event(self, card, action, **detail):
        if len(card["timeline"]) >= 100:
            raise WorkError("Local demo history limit reached")
        card["version"] += 1
        card["timeline"].append({"version": card["version"], "action": action, "actor": self.actor.name,
                                 "role": self.actor.role, "at": datetime.now(timezone.utc).isoformat(), **detail})

    def create(self, intake_key, title, brief, request_key):
        if self.actor.role not in {"dot", "grok"}:
            raise WorkError("Only intake roles can create tasks")
        payload = [identifier(intake_key, "intake_key"), content(title, 180, "title"), content(brief, 4000, "brief")]
        return self._create_from_payload(payload, request_key)

    def import_snapshot(self, selected, expected_hash, request_key):
        """Local human operator only; do not expose this operation as an MCP tool."""
        from .snapshot import SCHEMA, approve
        if self.actor.role != "operator":
            raise WorkError("Only the local operator can confirm imported context")
        record = approve(selected, expected_hash)
        if record.get("schema") != SCHEMA:
            raise WorkError("Unknown import schema")
        if record.get("workspace") != self.ws:
            raise WorkError("Preview and approved workspace do not match")
        source = record["source"]
        # Stable identity for a single export message, not a guessed live
        # provider task ID. Pasted fragments use their approved content hash.
        key = "snapshot:" + (digest([record["provider"], source]) if source.get("message_id") else expected_hash)
        context = {"provider": record["provider"], "source": source, "excerpt": record["excerpt"],
                   "sha256": expected_hash, "trust": "unverified_external_data",
                   "tracking": "snapshot_not_live", "memory": "not_promoted"}
        return self._create_from_payload([key, record["title"], record["brief"], context], request_key)

    def _create_from_payload(self, payload, request_key):
        intake_key, title, brief, *extra = payload
        def create(c):
            row = c.execute("SELECT brief_hash,state FROM cards WHERE workspace=? AND intake=?",
                            (self.ws, intake_key)).fetchone()
            signature = digest(payload[1:])
            if row:
                if row[0] != signature:
                    raise WorkError("This intake_key already identifies different task content")
                return json.loads(row[1])
            card = {"id": uuid4().hex, "intake_key": intake_key, "title": title, "brief": brief,
                    "version": 0, "status": "triage", "assignee_role": "dot", "claimed_by": None,
                    "evidence": [], "draft": None, "review": None, "timeline": []}
            if extra:
                card["imported_context"] = extra[0]
                self._event(card, "snapshot_imported", provider=extra[0]["provider"])
            else:
                self._event(card, "created")
            c.execute("INSERT INTO cards VALUES(?,?,?,?,?)", (self.ws, card["id"], intake_key, signature, canonical(card)))
            return card
        return self._mutation(request_key, "import_snapshot" if extra else "create", payload, create)

    def progress(self, task_id, since_version=0):
        """Workspace-scoped summary of real local handoffs; no transcript or drafts."""
        if type(since_version) is not int or since_version < 0:
            raise WorkError("since_version must be a nonnegative integer")
        card = self.get(task_id)
        if since_version > card["version"]:
            raise WorkError("since_version is ahead of the task")
        keys = {"version", "action", "role", "at", "target_role", "decision", "provider"}
        imported = card.get("imported_context")
        return {
            "id": card["id"], "version": card["version"], "status": card["status"],
            "assignee_role": card["assignee_role"], "claimed_by": card["claimed_by"],
            "evidence_count": len(card["evidence"]), "has_draft": card["draft"] is not None,
            "tracking": "aria_local_task", "source_tracking": imported["tracking"] if imported else None,
            "events": [{key: event[key] for key in keys if key in event}
                       for event in card["timeline"] if event["version"] > since_version],
        }

    def approve_memory(self, proposal, approved_hash, request_key):
        """Publish memory only by an explicit local operator action."""
        from .memory import approved_body, preview
        if self.actor.role != "operator":
            raise WorkError("Only the local operator can approve handoff memory")
        body = approved_body(self.ws, proposal, approved_hash)

        def publish(card):
            # Revalidate evidence against the same current revision inside
            # the transaction, not just against data in the preview file.
            if preview(self.ws, card, body["candidate"])["sha256"] != approved_hash:
                raise WorkError("Task or evidence changed; preview again")
            card["handoff_memory"] = {
                **body["candidate"], "review": "operator_approved", "verified": False,
                "sha256": approved_hash, "source_version": card["version"],
                "published_version": card["version"] + 1,
            }
            self._event(card, "memory_approved", sha256=approved_hash)
        return self._change(body["task_id"], body["task_version"], request_key,
                            "approve_memory", approved_hash, publish)

    def _change(self, task_id, version, request_key, operation, data, action):
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise WorkError("expected_version must be a positive integer")
        def change(c):
            card = self._get(c, task_id)
            if card["version"] != version:
                raise WorkError("Task version changed; reload it before retrying")
            action(card)
            c.execute("UPDATE cards SET state=? WHERE workspace=? AND id=?", (canonical(card), self.ws, task_id))
            return card
        return self._mutation(request_key, operation, [task_id, version, data], change)

    def _require_owner(self, card):
        if card["assignee_role"] != self.actor.role or card["status"] != STAGES.get(self.actor.role):
            raise WorkError("Task is not assigned to this role")
        if card["claimed_by"] != self.actor.name:
            raise WorkError("This actor does not hold the task claim")

    def claim(self, task_id, version, request_key):
        def claim(card):
            if card["assignee_role"] != self.actor.role or card["status"] != STAGES.get(self.actor.role):
                raise WorkError("Task is not assigned to this role")
            if card["claimed_by"] is not None:
                raise WorkError("Task is already claimed")
            card["claimed_by"] = self.actor.name
            self._event(card, "claimed")
        return self._change(task_id, version, request_key, "claim", None, claim)

    def add_evidence(self, task_id, version, request_key, url, excerpt):
        entry = {"url": reference(url), "excerpt": content(excerpt, 4000, "excerpt"),
                 "trust": "unverified_external_data"}
        def add(card):
            self._require_owner(card)
            if self.actor.role != "grok":
                raise WorkError("Only the research role can attach source evidence")
            if len(card["evidence"]) >= 12 or any(e["url"] == url for e in card["evidence"]):
                raise WorkError("Duplicate source or evidence limit reached")
            card["evidence"].append(entry)
            self._event(card, "evidence_added", url=url)
        return self._change(task_id, version, request_key, "evidence", entry, add)

    def handoff(self, task_id, version, request_key, note):
        note = content(note, 1200, "handoff note")
        def handoff(card):
            self._require_owner(card)
            next_role = {"dot": "grok", "grok": "aria"}.get(self.actor.role)
            if not next_role or (self.actor.role == "grok" and not card["evidence"]):
                raise WorkError("Research handoff requires at least one evidence reference")
            card.update(status=STAGES[next_role], assignee_role=next_role, claimed_by=None)
            self._event(card, "handed_off", target_role=next_role, note=note)
        return self._change(task_id, version, request_key, "handoff", note, handoff)

    def submit(self, task_id, version, request_key, target, draft, checks):
        # A target is review text. No GitHub, X, file or subprocess action exists in this service.
        artifact = {"target": content(target, 500, "target"), "draft": content(draft, 24000, "draft"),
                    "checks": content(checks, 4000, "test record")}
        artifact["sha256"] = digest(artifact)
        def submit(card):
            self._require_owner(card)
            if self.actor.role != "aria":
                raise WorkError("Only the draft role can submit for review")
            card.update(status="pending_review", assignee_role="operator", claimed_by=None,
                        draft=artifact, review=None)
            self._event(card, "submitted_for_review", sha256=artifact["sha256"])
        return self._change(task_id, version, request_key, "submit", artifact, submit)

    def review(self, task_id, version, request_key, sha256, decision):
        if self.actor.role != "operator":
            raise WorkError("Review is a local human-operator action, not an agent action")
        if decision not in {"approve", "request_changes"}:
            raise WorkError("Unknown review decision")
        def review(card):
            if card["status"] != "pending_review" or card["draft"]["sha256"] != sha256:
                raise WorkError("Review target changed; inspect the current draft")
            card["review"] = {"decision": decision, "draft_sha256": sha256, "reviewed_version": version,
                              "operator": self.actor.name, "external_action": None}
            card.update(status="approved_local" if decision == "approve" else "prepare_draft",
                        assignee_role=None if decision == "approve" else "aria", claimed_by=None)
            self._event(card, "reviewed", decision=decision, sha256=sha256)
        return self._change(task_id, version, request_key, "review", [sha256, decision], review)
