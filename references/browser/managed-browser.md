# Managed Browser & CDP Control Guide

This skill uses a **visible, persistent, locally controlled Chromium/Google Chrome window** so the user can log into 超星学习通 (Chaoxing) manually while subsequent agent turns reuse the live session over Chrome DevTools Protocol (CDP) — with zero extra Python packages required.

## Architecture & Defaults

| Component | Default Value | Purpose |
|---|---|---|
| Browser binary | Auto-detected Chromium binary (macOS `.app` bundle, Linux `PATH`, or Windows Chrome/Edge; override via `--browser` / `MANAGED_BROWSER_BIN`) | Visible desktop window (never headless) |
| Dedicated profile | `$HOME/.nwafu-db-practicum/chrome-profile` | Keeps Chaoxing cookies & login session persistent across turns; required by Chrome 136+ for remote debugging |
| CDP endpoint | `http://127.0.0.1:9222` (auto-picks `9222..9239` if busy) | Localhost-only Chrome DevTools Protocol HTTP + WebSocket interface |
| State file | `$HOME/.nwafu-db-practicum/browser-state.json` | Records active port, WebSocket URL, profile path, and PID for `cdp_client.py` and Chaoxing scripts |
| Default URL | `https://i.chaoxing.com` | Redirects to Chaoxing login when signed out, or opens the user's course space directly once logged in |

### Useful Chaoxing / NWAFU Entry URLs

- **General Chaoxing entry (default):** `https://i.chaoxing.com`
  - Unauthenticated users redirect cleanly to `https://passport2.chaoxing.com/login?fid=&newversion=true&refer=https%3A%2F%2Fi.chaoxing.com` (supports 学习通 App 扫码登录, phone/password, and 单位账号登录).
- **NWAFU institutional login (`fid=2298`):** `https://passport2.chaoxing.com/login?fid=2298&newversion=true&refer=https%3A%2F%2Fi.chaoxing.com` (launch with `--nwafu`).
- **NWAFU Chaoxing portal:** `https://nwsuaf.fanya.chaoxing.com/portal` (西北农林科技大学网络教学平台).

## Scripts

### 1. Launch or Reuse the Managed Browser

```bash
bash scripts/browser/launch_managed_browser.sh
```

Common options:

```bash
# Open NWAFU institutional Chaoxing login (fid=2298)
bash scripts/browser/launch_managed_browser.sh --nwafu

# Open a specific URL (or open an extra tab if already running)
bash scripts/browser/launch_managed_browser.sh --url "https://i.chaoxing.com" --open-tab

# Override port or profile directory
bash scripts/browser/launch_managed_browser.sh --port 9223 --profile "$HOME/.nwafu-db-practicum/chrome-profile"
```

Behavior:
- On macOS, launches the `.app` bundle via `open -na <App.app> --args ...` (LaunchServices) so the window lives completely outside the shell's process group and stays open across turns; on Linux/Windows falls back to a detached `start_new_session` / `DETACHED_PROCESS` spawn.
- If the managed browser for the same `--profile` is already running and reachable over CDP, it reuses the running instance instead of spawning a conflicting Chrome process.

### 2. Inspect & Control via CDP (`scripts/browser/cdp_client.py`)

Pure Python 3 standard library (`python3` 3.12+ verified; no `playwright` or `websockets` installation needed). Automatically reads the active port from `~/.nwafu-db-practicum/browser-state.json`.

```bash
# Check browser health and open tabs
python3 scripts/browser/cdp_client.py status

# List page targets as JSON
python3 scripts/browser/cdp_client.py tabs --json

# Open a new tab or navigate an existing tab
python3 scripts/browser/cdp_client.py open "https://i.chaoxing.com"
python3 scripts/browser/cdp_client.py navigate "https://i.chaoxing.com" --match chaoxing

# Read visible page text (e.g., practicum prompt or course dashboard)
python3 scripts/browser/cdp_client.py text --match chaoxing

# Evaluate read-only JS in a tab
python3 scripts/browser/cdp_client.py eval "document.title" --match chaoxing

# Export authenticated Chaoxing cookies for scripts/chaoxing/
python3 scripts/browser/cdp_client.py cookies --domain chaoxing.com --format header
python3 scripts/browser/cdp_client.py cookies --domain chaoxing.com --format json

# Capture a screenshot of the current tab
python3 scripts/browser/cdp_client.py screenshot /tmp/chaoxing-tab.png --match chaoxing

# Gracefully close only the managed browser instance
python3 scripts/browser/cdp_client.py stop
```

## Pairing with `scripts/chaoxing/`

Once the user finishes logging into 超星学习通 in the managed Chrome window:
1. Verify login succeeded via `python3 scripts/browser/cdp_client.py tabs` (URL moves from `passport2.chaoxing.com/login` to `i.chaoxing.com` or `mooc*.chaoxing.com`).
2. Extract live session cookies (including `HttpOnly` auth cookies such as `UID`, `_uid`, `uf`, `vc3`, `_d`, `fid`):
   ```bash
   python3 scripts/browser/cdp_client.py cookies --domain chaoxing.com --format header
   ```
3. Pass the exported cookie header or JSON directly into the `chaoxing-api` helper scripts under `scripts/chaoxing/`.

## Human-in-the-Loop Policy & Safety

- **Manual login only:** Always leave login forms, QR codes, SMS verification, NWAFU SSO, and any CAPTCHAs/anti-bot checks for the user to complete directly in the visible browser window. Never attempt to bypass or automate login gates or CAPTCHAs.
- **Localhost isolation:** CDP binds strictly to `127.0.0.1` and `cdp_client.py` refuses non-local WebSocket hosts.
- **Profile isolation:** Uses `$HOME/.nwafu-db-practicum/chrome-profile` so the user's personal default Chrome profile is never modified or locked.

## Troubleshooting

- **CDP port does not open on Chrome 136+:** Chrome 136+ ignores `--remote-debugging-port` unless `--user-data-dir` points to a non-default directory. Always use `launch_managed_browser.sh` (which sets `--user-data-dir=$HOME/.nwafu-db-practicum/chrome-profile`).
- **Port 9222 already occupied:** `launch_managed_browser.sh` automatically selects the next free port in `9222..9239` and writes it to `~/.nwafu-db-practicum/browser-state.json`.
- **Direct verification with `curl`:**
  ```bash
  curl -s http://127.0.0.1:9222/json/version
  curl -s http://127.0.0.1:9222/json/list
  ```
