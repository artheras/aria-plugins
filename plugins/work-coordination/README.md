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
