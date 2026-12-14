"""Preview one explicit, local piece of user-selected context without a provider call."""
import json
from pathlib import Path

from .store import WorkError, content, digest, identifier

PROVIDERS = {"chatgpt", "claude", "grok"}
MAX_EXPORT_BYTES = 32 * (1 << 20)
MAX_TRANSCRIPT_BYTES = 4000
SCHEMA = "aria.work.context-snapshot.v1"


def _read_json(path):
    path = Path(path)
    if not path.is_file():
        raise WorkError("Select an existing regular local JSON file")
    try:
        with path.open("rb") as source:
            body = source.read(MAX_EXPORT_BYTES + 1)
        if len(body) > MAX_EXPORT_BYTES:
            raise WorkError("Local export exceeds 32 MiB; select a smaller export or paste an excerpt")
        return json.loads(body)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise WorkError("The selected file is not readable JSON. Extract the conversation JSON first.") from None


def _chatgpt_message(path, conversation_id, message_id):
    conversation_id = identifier(conversation_id, "conversation_id")
    message_id = identifier(message_id, "message_id")
    conversations = _read_json(path)
    if not isinstance(conversations, list):
        raise WorkError("Expected a ChatGPT conversations.json export")
    matches = [row for row in conversations if isinstance(row, dict)
               and conversation_id in (row.get("id"), row.get("conversation_id"))]
    if len(matches) != 1:
        raise WorkError("Select one exact conversation ID")
    mapping = matches[0].get("mapping")
    node = mapping.get(message_id) if isinstance(mapping, dict) else None
    message = node.get("message") if isinstance(node, dict) else None
    author = message.get("author") if isinstance(message, dict) else None
    role = author.get("role") if isinstance(author, dict) else None
    data = message.get("content") if isinstance(message, dict) else None
    if role not in {"user", "assistant"} or not isinstance(data, dict) or data.get("content_type") != "text":
        raise WorkError("Choose a user or assistant text message; tool output, attachments and system messages are excluded")
    parts = data.get("parts")
    if not isinstance(parts, list) or not parts or not all(isinstance(part, str) for part in parts):
        raise WorkError("Choose a text-only message")
    return role, content("\n".join(parts), MAX_TRANSCRIPT_BYTES, "selected text")


def preview(provider, title, brief, *, workspace, path, conversation_id=None, message_id=None):
    if provider not in PROVIDERS:
        raise WorkError("Select chatgpt, claude or grok")
    if conversation_id is not None or message_id is not None:
        if provider != "chatgpt" or conversation_id is None or message_id is None:
            raise WorkError("Only ChatGPT JSON selections use both conversation_id and message_id")
        role, text = _chatgpt_message(path, conversation_id, message_id)
        source = {"kind": "user_selected_export_message", "conversation_id": conversation_id,
                  "message_id": message_id, "author_role": role}
    else:
        # A text snippet selected by the operator, not a parser for an
        # undocumented vendor archive. Never load a whole conversation ZIP.
        excerpt_path = Path(path)
        try:
            if not excerpt_path.is_file():
                raise OSError("not a regular file")
            with excerpt_path.open("rb") as f:
                excerpt = f.read(MAX_TRANSCRIPT_BYTES + 1)
            text = content(excerpt.decode("utf-8"), MAX_TRANSCRIPT_BYTES, "selected text")
        except (OSError, UnicodeDecodeError):
            raise WorkError("Select a UTF-8 text file containing only the excerpt you want to share") from None
        source = {"kind": "operator_selected_excerpt"}
    result = {"schema": SCHEMA, "provider": provider, "workspace": identifier(workspace, "workspace"),
              "title": content(title, 180, "title"),
              "brief": content(brief, 4000, "brief"), "source": source, "excerpt": text}
    return {**result, "sha256": digest(result)}


def approve(selected, expected_hash):
    if not isinstance(expected_hash, str) or selected.get("sha256") != expected_hash:
        raise WorkError("Selection changed or was not confirmed; preview it again and use that SHA-256")
    body = {k: v for k, v in selected.items() if k != "sha256"}
    if digest(body) != expected_hash:
        raise WorkError("Selection changed; preview again")
    return body
