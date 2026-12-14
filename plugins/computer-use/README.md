# Aria Computer Use Plugin

Connects Aria hosts to the standalone [`artheras/aria-computer-use`](https://github.com/artheras/aria-computer-use) MCP server (19 Playwright browser tools + 11 macOS desktop tools with host-approved Notch HUD / CLI gating).

## Setup

```bash
git clone https://github.com/artheras/aria-computer-use.git
cd aria-computer-use
npm ci && npm run build
cd macos && swift build -c release
```

Update `mcp.json` with the built `dist/cli.js` path and explicitly authorize target origins in `ARIA_COMPUTER_ORIGINS`.
