# Aria Creative & Media Plugin

A standalone stdio MCP server for Figma inspection, Canva assets and autofill,
image generation/editing, and Kling or Runway video status and submission.

## Local setup

Use Python 3.10 or newer. From the repository root:

```sh
python -m venv .venv
.venv/bin/python -m pip install requests Pillow PyJWT
PYTHONPATH=plugins/creative-media/python .venv/bin/python -m aria_creative.mcp_server
```

The server expects newline-delimited JSON-RPC on stdin. To use it from an MCP
client, merge the entry from [mcp.json](mcp.json) into your client configuration,
set the command to your virtual environment's Python, and set `PYTHONPATH` to the
absolute path of `plugins/creative-media/python`. This does not authorize any
provider. On Windows the virtual environment executable is `.venv\Scripts\python.exe`.

Figma tools accept a file key, not a full URL. Canva asset names come from the
local filename. Video polling returns a status and, on success, a provider link;
it does not automatically download the video. Image tools return a generated
artifact path rather than writing to a caller-supplied destination. Artifacts
are stored under `ARIA_CONFIG_DIR/artifacts` (default: `~/.arthera/artifacts`).

Image calls can incur charges. Use `creative_image_estimate_cost` first and have
the host obtain explicit user approval before making a generation or edit
call with `confirmed: true`. The estimate is illustrative, not a live quote,
and the confirmation field does not replace the host's approval controls.
Only enable tools that submit paid jobs in a client that enforces those controls.

## Run offline tests

```sh
.venv/bin/python -m pip install pytest
PYTHONPATH=plugins/creative-media/python .venv/bin/python -m pytest -q plugins/creative-media/tests
```

Tests start the actual stdio entrypoint and mock provider requests. They do not
require credentials, submit live jobs or confirm provider compatibility.

## Check your setup offline

From the repository root, using the same Python as your MCP host:

```sh
PYTHONPATH=plugins/creative-media/python .venv/bin/python -m aria_creative.doctor
```

You can also call the read-only `creative_doctor` tool from a connected MCP
client. It reports Python dependencies, missing/incomplete provider
configuration, and whether a locally cached Canva authorization needs refresh
or reconnect. Figma reads its token from `FIGMA_API_KEY` or `data.figma.api_key`
in the standard `ARIA_CONFIG_DIR/providers.json`.

A `configured` result means prerequisites were found locally, not that a
provider accepted the token or granted permissions. The check never prints
credentials, refreshes tokens, writes configuration, or calls providers.
