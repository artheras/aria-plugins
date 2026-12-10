"""Durable, versioned local assignments from one reviewed handoff item."""
from contextlib import closing
import json
from uuid import uuid4

from . import margin_gate
from .store import STAGES, TASK_ID, WorkError, canonical, content, digest, identifier, reference

MAX_ATTEMPTS = 3

SQL = """
CREATE TABLE IF NOT EXISTS subtasks(
  workspace TEXT NOT NULL, id TEXT NOT NULL, parent_id TEXT NOT NULL,
  memory_sha TEXT NOT NULL, step_index INTEGER NOT NULL, state TEXT NOT NULL,
  PRIMARY KEY(workspace,id), UNIQUE(workspace,parent_id,memory_sha,step_index)
);
"""


class Subtasks:
    def __init__(self, store):
        self.store = store
        with closing(store.connect()) as c:
            c.executescript(SQL)

    @property
    def actor(self):
        return self.store.actor

    def _operator(self):
        if self.actor.role != "operator":
            raise WorkError("Only the local operator can assign or retry subtasks")

    def _parent(self, c, parent_id, version, memory_sha):
        parent = self.store._get(c, parent_id)
        memory = parent.get("handoff_memory")
        if (parent["status"] != "approved_local" or not memory or parent["version"] != version
                or memory["published_version"] != version or memory["sha256"] != memory_sha):
            raise WorkError("Parent revision or approved handoff changed; review it before assigning or continuing")
        return parent, memory

    def _read(self, c, subtask_id):
        if not isinstance(subtask_id, str) or not TASK_ID.fullmatch(subtask_id):
            raise WorkError("Subtask not found")
        row = c.execute("SELECT state FROM subtasks WHERE workspace=? AND id=?",
                        (self.store.ws, subtask_id)).fetchone()
        if not row:
            raise WorkError("Subtask not found")
        value = json.loads(row[0])
        if self.actor.role != "operator" and not self._assignee(value):
            raise WorkError("Subtask not found")
        return value

    def _assignee(self, subtask):
        return ((self.actor.role, self.actor.name) ==
                (subtask["assignee_role"], subtask["assignee_actor"]))

    def get(self, subtask_id):
        with closing(self.store.connect()) as c:
            item = self._read(c, subtask_id)
            try:
                self._parent(c, item["parent_id"], item["parent_version"], item["memory_sha256"])
                item["source_current"] = True
            except WorkError:
                item["source_current"] = False
            return item

    def list_for_parent(self, parent_id):
        with closing(self.store.connect()) as c:
            c.execute("BEGIN")
            parent = self.store._get(c, parent_id)
            current = parent.get("handoff_memory") or {}
            rows = c.execute("SELECT state FROM subtasks WHERE workspace=? AND parent_id=? ORDER BY step_index,id",
                             (self.store.ws, parent_id)).fetchall()
            items = []
            for row in rows:
                item = json.loads(row[0])
                if self.actor.role == "operator" or self._assignee(item):
                    item["source_current"] = (parent["status"] == "approved_local"
                                              and current.get("published_version") == parent["version"] == item["parent_version"]
                                              and current.get("sha256") == item["memory_sha256"])
                    items.append(item)
            return items

    def assign(self, parent, version, sha256, step, role, actor, criteria, request_key, margin_input=None):
        self._operator()
        if type(version) is not int or version < 1 or type(step) is not int or step < 1:
            raise WorkError("Use a positive approved revision and step number")
        if role not in STAGES:
            raise WorkError("Choose an existing local agent role")
        assignee = identifier(actor, "assignee actor")
        criteria = content(criteria, 600, "completion criteria")
        gate = margin_gate.normalize(margin_input) if margin_input is not None else None
        values = [parent, version, sha256, step, role, assignee, criteria]
        if gate is not None:
            values.append(gate)

        def create(c):
            parent_card, memory = self._parent(c, parent, version, sha256)
            if gate is not None and gate["input"]["source_url"] not in {e["url"] for e in parent_card["evidence"]}:
                raise WorkError("Margin input source must already be attached to the parent task")
            if step > len(memory["next_steps"]):
                raise WorkError("That step is not in the reviewed handoff")
            key = (self.store.ws, parent, sha256, step)
            row = c.execute("SELECT state FROM subtasks WHERE workspace=? AND parent_id=? AND memory_sha=? AND step_index=?", key).fetchone()
            if row:
                task = json.loads(row[0])
                if (task["assignee_role"], task["assignee_actor"], task["completion_criteria"],
                        task.get("margin_gate")) != (role, assignee, criteria, gate):
                    raise WorkError("This reviewed step already has an assignment")
                return task
            task = {"id": uuid4().hex, "parent_id": parent, "parent_version": version, "memory_sha256": sha256,
                    "step": step, "instruction": memory["next_steps"][step - 1], "completion_criteria": criteria,
                    "assignee_role": role, "assignee_actor": assignee, "version": 0, "attempt": 0,
                    "status": "queued", "result": None, "timeline": []}
            if gate is not None:
                task["margin_gate"] = gate
            self.store._event(task, "assigned")
            c.execute("INSERT INTO subtasks VALUES(?,?,?,?,?,?)", (key[0],task["id"],*key[1:],canonical(task)))
            return task
        return self.store._mutation(request_key, "subtask_assign", values, create)

    def _change(self, task_id, version, request_key, operation, payload, action):
        if type(version) is not int or version < 1:
            raise WorkError("expected_version must be a positive integer")

        def update(c):
            item = self._read(c, task_id)
            if item["version"] != version:
                raise WorkError("Subtask version changed; reload before acting")
            parent, _ = self._parent(c, item["parent_id"], item["parent_version"], item["memory_sha256"])
            action(item, parent)
            c.execute("UPDATE subtasks SET state=? WHERE workspace=? AND id=?",
                      (canonical(item), self.store.ws, task_id))
            return item
        return self.store._mutation(request_key, operation, [task_id, version, payload], update)

    def claim(self, task_id, version, request_key):
        def claim(item, _):
            if not self._assignee(item) or item["status"] != "queued" or item["attempt"] >= MAX_ATTEMPTS:
                raise WorkError("Only the assigned agent can start a queued attempt")
            item["status"] = "running"
            item["attempt"] += 1
            self.store._event(item, "attempt_started", attempt=item["attempt"])
        return self._change(task_id, version, request_key, "subtask_claim", None, claim)

    def finish(self, task_id, version, request_key, outcome, summary, source_urls, numeric_claims=None):
        if outcome not in {"completed", "failed"}:
            raise WorkError("Use completed or failed")
        summary = content(summary, 1600, "result summary")
        if not isinstance(source_urls, list) or len(source_urls) > 6:
            raise WorkError("Provide up to six source URLs")
        sources = [reference(x) if isinstance(x, str) else None for x in source_urls]
        if None in sources or len(set(sources)) != len(sources):
            raise WorkError("Use distinct attached source URLs")
        if outcome == "completed" and not sources:
            raise WorkError("Attach at least one existing source to a completed result")

        def finish(item, parent):
            if not self._assignee(item) or item["status"] != "running":
                raise WorkError("Only the assigned running attempt can report a result")
            if not set(sources).issubset({entry["url"] for entry in parent["evidence"]}):
                raise WorkError("Result contains a source outside the parent task")
            check = None
            gate = item.get("margin_gate")
            if outcome == "completed" and gate is not None:
                if gate["input"]["source_url"] not in sources:
                    raise WorkError("The approved margin input source must be cited")
                check = margin_gate.check(gate, numeric_claims)
            elif numeric_claims is not None:
                raise WorkError("Numeric claims are accepted only for completed margin-gated attempts")
            if check is not None and check["status"] == "mismatch":
                item["status"] = "failed"
                item["result"] = None
                item["numeric_check"] = check
                self.store._event(item, "numeric_verification_failed", attempt=item["attempt"],
                                  mismatch_fields=check["mismatches"], input_sha256=check["input_sha256"])
                return
            item["status"] = "result_pending_review" if outcome == "completed" else "failed"
            item["result"] = {"summary": summary, "source_urls": sources, "verified": False}
            if check is not None:
                item["numeric_check"] = check
                # Only this structured receipt is numerically checked. A model
                # may still contradict it in the unrestricted narrative.
                item["result"]["numeric_check"] = check
                item["result"]["summary_trust"] = "agent_narrative_not_verified"
            item["result"]["sha256"] = digest([item["id"], item["attempt"], outcome, item["result"]])
            self.store._event(item, "result_reported", outcome=outcome, attempt=item["attempt"],
                              source_count=len(sources), sha256=item["result"]["sha256"])
        payload = [outcome, summary, sources]
        if numeric_claims is not None:
            payload.append(numeric_claims)
        return self._change(task_id, version, request_key, "subtask_finish", payload, finish)

    def retry(self, task_id, version, request_key, reason):
        self._operator()
        reason = content(reason, 400, "retry reason")

        def retry(item, _):
            if item["status"] not in {"running", "failed"} or item["attempt"] >= MAX_ATTEMPTS:
                raise WorkError("Only an interrupted/failed attempt within the retry budget can be restarted")
            item["status"] = "queued"
            item["result"] = None
            item.pop("numeric_check", None)
            self.store._event(item, "retry_queued", reason=reason, invalidated_attempt=item["attempt"])
        return self._change(task_id, version, request_key, "subtask_retry", reason, retry)


    def review(self, task_id, version, request_key, sha256):
        self._operator()

        def review(item, _):
            if item["status"] != "result_pending_review" or item["result"]["sha256"] != sha256:
                raise WorkError("Result is not pending review or the reviewed hash changed")
            if item.get("margin_gate") and item["result"].get("numeric_check", {}).get("status") != "passed":
                raise WorkError("Margin arithmetic must pass before review")
            item["status"] = "reviewed_local"
            self.store._event(item, "result_reviewed", sha256=sha256)
        return self._change(task_id, version, request_key, "subtask_review", sha256, review)
