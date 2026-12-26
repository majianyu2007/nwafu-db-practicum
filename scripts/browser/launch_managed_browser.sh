#!/usr/bin/env bash
set -euo pipefail

DEFAULT_URL="https://i.chaoxing.com"
NWAFU_LOGIN_URL="https://passport2.chaoxing.com/login?fid=2298&newversion=true&refer=https%3A%2F%2Fi.chaoxing.com"
DEFAULT_PORT="9222"
DEFAULT_PROFILE="$HOME/.nwafu-db-practicum/chrome-profile"
DEFAULT_STATE_FILE="$HOME/.nwafu-db-practicum/browser-state.json"
DEFAULT_LOG_FILE="$HOME/.nwafu-db-practicum/chrome.log"

URL="${MANAGED_BROWSER_URL:-$DEFAULT_URL}"
PORT="${MANAGED_BROWSER_PORT:-$DEFAULT_PORT}"
PORT_EXPLICIT=0
PROFILE_DIR="${MANAGED_BROWSER_PROFILE:-$DEFAULT_PROFILE}"
STATE_FILE="${MANAGED_BROWSER_STATE_FILE:-$DEFAULT_STATE_FILE}"
LOG_FILE="${MANAGED_BROWSER_LOG_FILE:-$DEFAULT_LOG_FILE}"
BROWSER_BIN="${MANAGED_BROWSER_BIN:-}"
OPEN_TAB_IF_RUNNING=0
WAIT_SECONDS=15

usage() {
  cat <<'EOF'
Usage: launch_managed_browser.sh [options]

Launch (or reuse) a visible, persistent Chromium-based browser with a dedicated
profile directory and localhost Chrome DevTools Protocol (CDP) debugging port.

Options:
  --url <url>        URL to open (default: https://i.chaoxing.com)
  --nwafu            Open NWAFU institutional Chaoxing login (fid=2298)
  --port <port>      Local CDP port on 127.0.0.1 (default: 9222, auto-selects if busy)
  --profile <dir>    Dedicated Chrome user-data-dir (default: ~/.nwafu-db-practicum/chrome-profile)
  --browser <path>   Explicit browser executable path
  --open-tab         If the managed browser is already running, open --url in a new tab
  -h, --help         Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --url)
      URL="${2:?missing value for --url}"
      shift 2
      ;;
    --nwafu)
      URL="$NWAFU_LOGIN_URL"
      shift
      ;;
    --port)
      PORT="${2:?missing value for --port}"
      PORT_EXPLICIT=1
      shift 2
      ;;
    --profile)
      PROFILE_DIR="${2:?missing value for --profile}"
      shift 2
      ;;
    --browser)
      BROWSER_BIN="${2:?missing value for --browser}"
      shift 2
      ;;
    --open-tab)
      OPEN_TAB_IF_RUNNING=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

detect_browser() {
  if [[ -n "$BROWSER_BIN" ]]; then
    if [[ -x "$BROWSER_BIN" ]]; then
      echo "$BROWSER_BIN"
      return 0
    fi
    echo "Error: specified browser is not executable: $BROWSER_BIN" >&2
    return 1
  fi

  local candidates=(
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"
    "/Applications/Chromium.app/Contents/MacOS/Chromium"
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"
    "/c/Program Files/Google/Chrome/Application/chrome.exe"
    "/c/Program Files (x86)/Google/Chrome/Application/chrome.exe"
    "/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"
    "/c/Program Files/Microsoft/Edge/Application/msedge.exe"
  )
  local c
  for c in "${candidates[@]}"; do
    if [[ -x "$c" ]]; then
      echo "$c"
      return 0
    fi
  done

  local cmd
  for cmd in google-chrome google-chrome-stable chromium chromium-browser microsoft-edge brave-browser chrome msedge; do
    if command -v "$cmd" >/dev/null 2>&1; then
      command -v "$cmd"
      return 0
    fi
  done

  echo "Error: no supported Chromium browser (Chrome/Edge/Chromium/Brave) found." >&2
  return 1
}

find_profile_pid() {
  ps -axo pid=,command= 2>/dev/null | python3 -c '
import sys
target_profile = sys.argv[1]
for line in sys.stdin:
    if f"--user-data-dir={target_profile}" in line and "--type=" not in line:
        parts = line.strip().split(None, 1)
        if parts and parts[0].isdigit():
            print(parts[0])
            break
' "$PROFILE_DIR" 2>/dev/null || true
}

port_is_listening() {
  local p="$1"
  python3 - "$p" <<'PY'
import socket, sys
port = int(sys.argv[1])
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.settimeout(0.3)
try:
    rc = s.connect_ex(("127.0.0.1", port))
finally:
    s.close()
sys.exit(0 if rc == 0 else 1)
PY
}

cdp_is_ready() {
  local p="$1"
  curl -sf --max-time 2 "http://127.0.0.1:${p}/json/version" >/dev/null 2>&1
}

find_existing_managed_port() {
  if [[ -f "$STATE_FILE" ]]; then
    local recorded_port recorded_profile
    recorded_port="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("port",""))' "$STATE_FILE" 2>/dev/null || true)"
    recorded_profile="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("profile_dir",""))' "$STATE_FILE" 2>/dev/null || true)"
    if [[ -n "$recorded_port" && "$recorded_profile" == "$PROFILE_DIR" ]] && cdp_is_ready "$recorded_port"; then
      echo "$recorded_port"
      return 0
    fi
  fi

  # Also check if a Chrome process using this exact profile dir already has a remote-debugging-port
  local proc_port
  proc_port="$(ps -axo command= | python3 -c '
import re, sys
target_profile = sys.argv[1]
for line in sys.stdin:
    if f"--user-data-dir={target_profile}" in line:
        m = re.search(r"--remote-debugging-port=(\d+)", line)
        if m:
            print(m.group(1))
            break
' "$PROFILE_DIR" 2>/dev/null || true)"
  if [[ -n "$proc_port" ]] && cdp_is_ready "$proc_port"; then
    echo "$proc_port"
    return 0
  fi

  return 1
}

open_url_via_cdp() {
  local p="$1"
  local target_url="$2"
  local encoded
  encoded="$(python3 -c 'import urllib.parse, sys; print(urllib.parse.quote(sys.argv[1], safe=":/?&=%#+-_.~"))' "$target_url")"
  curl -sf -X PUT --max-time 5 "http://127.0.0.1:${p}/json/new?${encoded}" >/dev/null 2>&1 \
    || curl -sf --max-time 5 "http://127.0.0.1:${p}/json/new?${encoded}" >/dev/null 2>&1 \
    || true
}

write_state_file() {
  local p="$1"
  local pid="$2"
  local bin="$3"
  mkdir -p "$(dirname "$STATE_FILE")"
  python3 - "$STATE_FILE" "$p" "$pid" "$bin" "$PROFILE_DIR" "$URL" <<'PY'
import datetime, json, sys, urllib.request

state_file, port, pid, browser_bin, profile_dir, initial_url = sys.argv[1:7]
port_int = int(port)
with urllib.request.urlopen(f"http://127.0.0.1:{port_int}/json/version", timeout=3) as resp:
    ver = json.loads(resp.read().decode("utf-8"))

state = {
    "port": port_int,
    "cdp_http": f"http://127.0.0.1:{port_int}",
    "cdp_ws": ver.get("webSocketDebuggerUrl", ""),
    "browser": ver.get("Browser", ""),
    "browser_bin": browser_bin,
    "pid": int(pid) if pid.isdigit() else None,
    "profile_dir": profile_dir,
    "initial_url": initial_url,
    "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
}
with open(state_file, "w", encoding="utf-8") as f:
    json.dump(state, f, ensure_ascii=False, indent=2)
PY
}

print_summary() {
  local p="$1"
  local mode="$2"
  python3 - "$p" "$PROFILE_DIR" "$STATE_FILE" "$mode" <<'PY'
import json, sys, urllib.request

port, profile_dir, state_file, mode = sys.argv[1:5]
base = f"http://127.0.0.1:{port}"
with urllib.request.urlopen(f"{base}/json/version", timeout=3) as resp:
    ver = json.loads(resp.read().decode("utf-8"))
with urllib.request.urlopen(f"{base}/json/list", timeout=3) as resp:
    targets = json.loads(resp.read().decode("utf-8"))

pages = [t for t in targets if t.get("type") == "page"]
print(f"status: {mode}")
print(f"browser: {ver.get('Browser', 'unknown')}")
print(f"cdp_http: {base}")
print(f"cdp_ws: {ver.get('webSocketDebuggerUrl', '')}")
print(f"profile_dir: {profile_dir}")
print(f"state_file: {state_file}")
print(f"open_pages: {len(pages)}")
for idx, t in enumerate(pages, 1):
    print(f"  [{idx}] {t.get('title', '')!r} -> {t.get('url', '')}")
PY
}

BROWSER_BIN="$(detect_browser)"

if existing_port="$(find_existing_managed_port)"; then
  if [[ "$OPEN_TAB_IF_RUNNING" -eq 1 ]]; then
    open_url_via_cdp "$existing_port" "$URL"
    sleep 1
  fi
  write_state_file "$existing_port" "" "$BROWSER_BIN"
  print_summary "$existing_port" "already_running"
  exit 0
fi

# Pick a free port if the default port is occupied by another service
if port_is_listening "$PORT"; then
  if [[ "$PORT_EXPLICIT" -eq 1 ]]; then
    echo "Error: requested port 127.0.0.1:${PORT} is already in use by another process." >&2
    exit 1
  fi
  found_free=0
  for candidate in $(seq 9222 9239); do
    if ! port_is_listening "$candidate"; then
      PORT="$candidate"
      found_free=1
      break
    fi
  done
  if [[ "$found_free" -ne 1 ]]; then
    echo "Error: no free port found in range 9222-9239." >&2
    exit 1
  fi
fi

mkdir -p "$PROFILE_DIR" "$(dirname "$STATE_FILE")" "$(dirname "$LOG_FILE")"

CHROME_ARGS=(
  "--remote-debugging-address=127.0.0.1"
  "--remote-debugging-port=${PORT}"
  "--user-data-dir=${PROFILE_DIR}"
  "--no-first-run"
  "--no-default-browser-check"
  "--disable-session-crashed-bubble"
  "--new-window"
  "$URL"
)

# Launch visible browser fully detached so it survives subshell / agent turn exit.
# On macOS, `open -na <App.app> --args ...` spawns via LaunchServices outside the shell's process group.
CHROME_PID=""
if [[ "$(uname -s)" == "Darwin" && "$BROWSER_BIN" == *".app/Contents/MacOS/"* ]] && command -v open >/dev/null 2>&1; then
  APP_BUNDLE="${BROWSER_BIN%%/Contents/MacOS/*}"
  open -na "$APP_BUNDLE" --args "${CHROME_ARGS[@]}"
else
  CHROME_PID="$(python3 - "$BROWSER_BIN" "$LOG_FILE" "${CHROME_ARGS[@]}" <<'PY'
import os, subprocess, sys
browser_bin, log_file = sys.argv[1], sys.argv[2]
args = sys.argv[3:]
kwargs = {
    "stdin": subprocess.DEVNULL,
    "close_fds": True,
}
if os.name == "nt":
    kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
else:
    kwargs["start_new_session"] = True
with open(log_file, "ab") as log_fp:
    proc = subprocess.Popen([browser_bin, *args], stdout=log_fp, stderr=log_fp, **kwargs)
print(proc.pid)
PY
)"
fi

# Wait for CDP to become reachable
ready=0
for _ in $(seq 1 $((WAIT_SECONDS * 2))); do
  if cdp_is_ready "$PORT"; then
    ready=1
    break
  fi
  sleep 0.5
done

if [[ "$ready" -ne 1 ]]; then
  echo "Error: browser launch requested but CDP on 127.0.0.1:${PORT} did not become ready within ${WAIT_SECONDS}s." >&2
  echo "Check log (if non-macOS launch): $LOG_FILE" >&2
  exit 1
fi

if [[ -z "$CHROME_PID" ]]; then
  CHROME_PID="$(find_profile_pid)"
fi

# Give the initial Chaoxing page a moment to complete its redirect and set document title
for _ in $(seq 1 10); do
  page_ready="$(python3 - "$PORT" <<'PY'
import json, sys, urllib.request
port = sys.argv[1]
try:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2) as r:
        tabs = [t for t in json.loads(r.read().decode()) if t.get("type") == "page"]
    for t in tabs:
        url = t.get("url", "")
        title = t.get("title", "")
        if url and url != "about:blank" and title and title != url:
            print("yes")
            sys.exit(0)
except Exception:
    pass
print("no")
PY
)"
  if [[ "$page_ready" == "yes" ]]; then
    break
  fi
  sleep 0.5
done

write_state_file "$PORT" "$CHROME_PID" "$BROWSER_BIN"
print_summary "$PORT" "launched"
