# Aria Work Coordination (local pilot)

An optional local-only work card store for a solo operator and multiple tool clients. Each card has a current owner role, a revision, source evidence, a draft, and a trace of its transitions. It shares only the context you explicitly select; it does **not** sign into ChatGPT, Claude, or Grok, synchronize histories, schedule cloud runs, send messages, or publish artifacts. This pilot does not add a second Chat/Work interface.

## Install and run the synthetic demo

```sh
python -m pip install './plugins/work-coordination'
aria-work demo --output ./work-demo
```

The demo uses three independent local stdio clients with fixed roles and stops at human review. The names `dot`, `grok`, and `aria` identify roles in the pilot, not authenticated vendor accounts. The demonstration includes no provider model calls and no external writes. A local host assigns a workspace and a role to each client via `ARIA_WORKSPACE`, `ARIA_WORK_ROLE`, `ARIA_WORK_ACTOR`, and an absolute `ARIA_WORK_DB`. Configure them at process launch; never expose this trusted local stdio adapter over HTTP or give remote/untrusted processes direct access to the database.

## Select external context and create a task

For ChatGPT, start with an official user export and select one exact conversation and one user/assistant text message in its extracted `conversations.json`. For Claude or Grok, save only the excerpt you want to share as a UTF-8 text file; this pilot does not parse their export archives. If a ChatGPT export is too large or has a different shape, explicitly select a plain-text excerpt instead. Preview includes exactly the text that will be shared inside the selected local workspace.

```sh
aria-work snapshot-preview --provider chatgpt --workspace research \
  --file conversations.json --conversation-id SELECTED_CONVERSATION_ID \
  --message-id SELECTED_MESSAGE_ID --title "FY2026 margin review" \
  --brief "Verify the selected figures and prepare a draft for review."
```

After reviewing that output, repeat the same input with `snapshot-import`, plus `--db ./research.sqlite3 --operator human-owner --request-key intake-001 --sha256 PREVIEW_HASH`. That command only runs locally as the operator; it is not a model-callable tool. The hash covers the content, task instructions, and target workspace. A changed selection requires a fresh preview. Imported text is tagged as unverified context. The store does not execute it or promote it to long-term memory; clients should treat it only as data.

## Follow progress

```sh
aria-work progress --db ./research.sqlite3 --workspace research --task TASK_ID
aria-work progress --db ./research.sqlite3 --workspace research --task TASK_ID --since-version 3
```

`work_progress` exposes the same workspace-scoped metadata over stdio: current status and assignee role, source count, draft presence, and events after the supplied revision. It excludes imported excerpts, research notes, and draft text. `snapshot_not_live` labels user-imported context; live events in the card represent real transitions inside Aria only. Review the exact draft revision and SHA-256 with the local `aria-work review` command. An approval is recorded locally and does not perform an external action.

## One-task, read-only agent and reviewed memory

Use the separate `aria-work-reader` command only with a trusted local host configuration: an existing absolute `ARIA_WORK_DB`, `ARIA_WORKSPACE`, and the exact selected `ARIA_WORK_TASK`. It opens the database read-only and exposes only `work_selected_context`, with no task-ID parameter, list operation, or write tool. The selected title, user-written brief, and evidence URLs are intentionally shared with that client. Raw imported messages, draft text, evidence excerpts, and private notes are not returned. Configure any cloud agent separately; this reader doesn't sign in or transmit data over HTTP.

An agent can suggest `candidate.json` with `conclusions` (array of text), `evidence` (array of `{"url":"…","note":"…"}` referring only to attached evidence), and `next_steps` (array of text). For a task whose draft is already reviewed:

```sh
aria-work memory-preview --db ./research.sqlite3 --workspace research --task TASK_ID \
  --file candidate.json > reviewed-memory.json
# Review the actual contents; copy the preview SHA-256 only if you want to publish it.
aria-work memory-approve --db ./research.sqlite3 --workspace research --operator human-owner \
  --file reviewed-memory.json --request-key memory-001 --sha256 PREVIEW_HASH
```

The proposal is not visible to other agents until approved, and a changed task revision requires a new preview. The saved memory is scoped to that card and marked human-approved, not independently verified. The next client can retrieve it by using the same one-task reader, and progress records the approval event without publishing the memory text.

## Turn a reviewed next step into an assignment

After a human approves handoff memory, the operator can explicitly assign one of its numbered next steps. Pass the current parent revision and approved memory hash, an exact agent role and actor ID, and a concrete finish condition:

```sh
aria-work subtask-assign --db ./research.sqlite3 --workspace research --operator human-owner \
  --parent TASK_ID --version CURRENT_PARENT_REV --sha256 APPROVED_MEMORY_HASH --step 1 \
  --role aria --assignee report-agent --done-when "Recompute both margins and cite the attached source" \
  --request-key assign-first-step
```

The trusted local stdio client for that exact identity can use `work_subtask_claim` and `work_subtask_finish`. Claim returns the new revision for that attempt. Results must cite existing task evidence; a completion becomes `result_pending_review`, not a verified outcome. The operator can find the result under its parent with `subtask-list`, then use `subtask-review` with the current subtask revision and exact result hash. Nothing is sent or written outside the local task store.

A local operator can requeue an interrupted or failed attempt with `subtask-retry`; only then can the worker claim the next attempt. Old completions are refused, identical request keys are idempotent, and retries stop after three claims. If the parent handoff changes, the old task is marked as from a stale source and cannot be advanced. This pilot records task transitions only: it does not execute or retry external side effects on an agent's behalf.

### Optional arithmetic gate: two-period gross margin

An operator can add `--margin-input selected-input.json` to `subtask-assign`. This fixes two ordered periods, one currency and scale, and one attached evidence URL. Example (synthetic numbers):

```json
{
  "source_url": "https://example.test/approved-margin-input",
  "currency": "USD",
  "scale": "units",
  "periods": [
    {"period": "FY2025", "revenue": "1000", "cost_of_revenue": "650"},
    {"period": "FY2026", "revenue": "1250", "cost_of_revenue": "750"}
  ]
}
```

The agent includes that source in `source_urls` and submits `numeric_claims` with `{"margins_pct":{"FY2025":"35.00","FY2026":"40.00"},"change_pp":"5.00"}`. The service independently recomputes `(revenue−cost)/revenue × 100` and the second minus first percentage-point change, using exact arithmetic and rounding each published value once to two decimal places. A mismatch is recorded as an unsuccessful attempt and cannot enter result review. A match yields a receipt bound to the selected input hash. It checks arithmetic only: it does not verify the source's truth, the agent's free text, or an Excel file. Other task types are unaffected.
