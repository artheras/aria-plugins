---
name: computer-use
description: Use the aria-computer-use MCP server for isolated browser automation and host-approved macOS desktop control.
---

# Aria Computer Use

1. Ensure `artheras/aria-computer-use` is built (`npm run build` and `cd macos && swift build -c release` on macOS).
2. Explicitly authorize allowed origins via `ARIA_COMPUTER_ORIGINS` (never wildcard `*` in production).
3. Observe before acting (`browser_observe` / `macos_observe` / `macos_screenshot`), and keep destructive actions gated by the host approval hook (Notch HUD on macOS or CLI/desktop prompt).
