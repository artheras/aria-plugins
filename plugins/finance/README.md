# Arthera Finance plugin

This plugin connects Codex, Claude Code and Aria Code to the shared
[Financial Service](https://github.com/artheras/financial-service). All financial
algorithms live in that repository. This catalogue contains workflow guidance,
metadata and configuration templates.

Install the service in its own Python 3.11+ virtual environment using that
repository's README. Install the Finance service separately from the Commerce tools.

Pinned hosted runtime: financial-service `5a47e80de7f23b2ce61c6ce9cf8ff4da5758bc26`, recorded in artheras/shared `a6c9be1c305384dcb2ab7993caf8c49038f7f66f`. Install that commit. A result with `provenance.market_quote` false is not a quote. `verified` null is not a pass.

For Cursor and Claude Code, the templates also register `aria-runtime mcp` as `aria-code`. Use `aria.verify.change` before saying a change passed. Copy `.mcp.json` into the project or into Cursor's MCP settings.

For Codex, register the service executable:

```sh
codex mcp add arthera-finance -- /absolute/path/to/financial-service/.venv/bin/arthera-financial-service
```

For Claude Code, add this marketplace and select the finance plugin, then set
the command in .mcp.json to the literal absolute service executable path (or put
its venv/bin on PATH). Alternatively:

```sh
claude mcp add --transport stdio arthera-finance -- /absolute/path/to/financial-service/.venv/bin/arthera-financial-service
```

For Aria Code, enter:

```text
/mcp finance install "/absolute/path/to/financial-service/.venv/bin/python"
/mcp reload
/skills add artheras/aria-plugins
/skills doctor
```

An already installed catalogue is not automatically overwritten.
You can also merge the entry from mcp.json into the actual Aria
mcp_servers.json, replacing command with the literal service executable path,
then restart. Skill installation does not register commands or MCP servers.
The commands/finance.md file is a workflow entrypoint for hosts that support it;
Aria's current skill installer does not create a new /finance slash command.

The canonical skill is plugins/finance/skills/finance; skills/finance is the
generated mirror for Aria. Invoke $finance:finance after installing it in Aria.
Codex can use the MCP tools directly, or install this skill folder in its skill
directory. codex.toml and .mcp.json show the same server in host-specific formats.
No financial calculations are duplicated in these wrappers.

The service exposes the 46 read-only tools listed in `artheras/financial-service` (including deterministic DCF valuation & sensitivity matrices, SEC due diligence red-flag screening, EDGAR filing monitoring, vertical SaaS/semiconductor KPIs, and pre-trade risk compliance gates). For zero-Python remote setups with pure-Rust `aria-native`, start the service with `--transport streamable-http --host 0.0.0.0 --port 8765` and point `.mcp.json` at its `"url"`. Networking defaults to off
in the service itself; the templates (mcp.json, .mcp.json, codex.toml) do not set
it, so the host environment decides. Supplied-data calculations work without
market credentials. To allow market data and SEC reads, set
FINANCIAL_SERVICE_NETWORK=1 in the environment of the host that starts the
service (for example, export it in the shell that starts Aria, Codex or Claude
Code); SEC reads additionally need EDGAR_USER_AGENT. Do not add it to the MCP
entry's env block unless you want to pin it for that host: a configured env value
overrides the host environment.

Activating $finance:finance narrows the model to these declared tools (allowed_tools in
skill-policy.json) plus Aria's core file tools. These are read-only data/analysis
tools and simulated backtests, with no trading or publication capability. MCP validation failures are reported as errors.

Broker account reads use per-user Financial Service profiles. Configure FINANCIAL_SERVICE_HOME and set FINANCIAL_SERVICE_BROKERS_ENABLED=1 in the host environment; real (non-paper) connections also need FINANCIAL_SERVICE_NETWORK=1 there. Follow the service's broker connection guide. The catalogue does not collect broker credentials, run an OAuth callback, or authorize trading.

Web, desktop and iOS consume the hosted service through the authenticated private
Arthera backend. The host installs a pinned service runtime, and each account
opts in after an MCP probe. Hosted mode always disables broker accounts and
trading; the broker instructions above apply only to separately configured
local user installations.
