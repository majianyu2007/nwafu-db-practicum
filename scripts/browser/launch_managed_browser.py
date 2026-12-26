#!/usr/bin/env python3
"""Cross-platform launcher for the persistent managed Chromium browser.

Pure Python 3.10+ stdlib; works on macOS, Linux, and Windows.
- Auto-detects Chrome / Edge / Chromium / Brave across all three OSes.
- Uses a dedicated persistent profile at ~/.nwafu-db-practicum/chrome-profile
  (on Windows: %USERPROFILE%\\.nwafu-db-practicum\\chrome-profile), satisfying
  Chrome 136+ remote-debugging requirements and keeping cookies across runs.
- Selects a free localhost CDP port in 9222..9239 (never binds externally).
- Idempotently reuses an already-running managed instance for the same profile.
- Launches visibly and detached so the browser survives subshell / agent exit.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_URL = "https://i.chaoxing.com"
NWAFU_LOGIN_URL = (
    "https://passport2.chaoxing.com/login"
    "?fid=2298&newversion=true&refer=https%3A%2F%2Fi.chaoxing.com"
)
DEFAULT_PORT = 9222
PORT_RANGE = range(9222, 9240)
DEFAULT_WAIT_SECONDS = 15.0


def _default_home_dir() -> Path:
    return Path.home() / ".nwafu-db-practicum"


def _default_profile_dir() -> Path:
    env = os.environ.get("MANAGED_BROWSER_PROFILE", "").strip()
    return Path(env).expanduser() if env else _default_home_dir() / "chrome-profile"


def _default_state_file() -> Path:
    env = (
        os.environ.get("MANAGED_BROWSER_STATE_FILE", "").strip()
        or os.environ.get("NWAFU_BROWSER_STATE_FILE", "").strip()
    )
    return Path(env).expanduser() if env else _default_home_dir() / "browser-state.json"


def _default_log_file() -> Path:
    env = os.environ.get("MANAGED_BROWSER_LOG_FILE", "").strip()
    return Path(env).expanduser() if env else _default_home_dir() / "chrome.log"


def _is_executable(path: Path) -> bool:
    if not path.is_file():
        return False
    if os.name == "nt":
        return path.suffix.lower() in {".exe", ".cmd", ".bat", ".com"} or os.access(path, os.X_OK)
    return os.access(path, os.X_OK)


def detect_browser(explicit_bin: str | None = None) -> str:
    """Locate a Chromium-family executable across macOS, Windows, and Linux."""
    candidate = (explicit_bin or os.environ.get("MANAGED_BROWSER_BIN", "")).strip()
    if candidate:
        p = Path(candidate).expanduser()
        if _is_executable(p):
            return str(p)
        resolved = shutil.which(candidate)
        if resolved:
            return resolved
        raise RuntimeError(f"Specified browser is not executable: {candidate}")

    system = platform.system()
    paths: list[Path] = []
    if system == "Darwin":
        apps = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
            str(Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            str(Path.home() / "Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
            str(Path.home() / "Applications/Chromium.app/Contents/MacOS/Chromium"),
            str(Path.home() / "Applications/Brave Browser.app/Contents/MacOS/Brave Browser"),
        ]
        paths.extend(Path(a) for a in apps)
    elif system == "Windows":
        roots = [
            os.environ.get("PROGRAMFILES", ""),
            os.environ.get("PROGRAMFILES(X86)", ""),
            os.environ.get("LOCALAPPDATA", ""),
        ]
        rel_bins = [
            r"Google\Chrome\Application\chrome.exe",
            r"Microsoft\Edge\Application\msedge.exe",
            r"Chromium\Application\chrome.exe",
            r"BraveSoftware\Brave-Browser\Application\brave.exe",
        ]
        for root in roots:
            if root:
                for rel in rel_bins:
                    paths.append(Path(root) / rel)
    else:
        linux_paths = [
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/microsoft-edge",
            "/usr/bin/microsoft-edge-stable",
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/snap/bin/chromium",
            "/usr/bin/brave-browser",
        ]
        paths.extend(Path(a) for a in linux_paths)

    for p in paths:
        if _is_executable(p):
            return str(p)

    cmd_names = (
        "google-chrome",
        "google-chrome-stable",
        "microsoft-edge",
        "microsoft-edge-stable",
        "chromium",
        "chromium-browser",
        "brave-browser",
        "chrome",
        "msedge",
        "brave",
    )
    for name in cmd_names:
        found = shutil.which(name)
        if found:
            return found

    raise RuntimeError(
        "No supported Chromium browser (Chrome/Edge/Chromium/Brave) found. "
        "Install one or pass --browser <path>."
    )


def port_is_listening(port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(0.3)
    try:
        return sock.connect_ex(("127.0.0.1", port)) == 0
    finally:
        sock.close()


def cdp_get_json(port: int, path: str, method: str = "GET", timeout: float = 2.0) -> Any:
    url = f"http://127.0.0.1:{port}{path}"
    req = urllib.request.Request(url, method=method, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def cdp_is_ready(port: int) -> bool:
    try:
        data = cdp_get_json(port, "/json/version", timeout=1.5)
        return isinstance(data, dict) and bool(data.get("webSocketDebuggerUrl"))
    except Exception:
        return False


def _norm_path_str(path_str: str) -> str:
    try:
        return os.path.normcase(str(Path(path_str).expanduser().resolve()))
    except OSError:
        return os.path.normcase(path_str)


def _list_browser_processes() -> list[tuple[int | None, str]]:
    """Best-effort listing of (pid, cmdline) without external dependencies."""
    system = platform.system()
    rows: list[tuple[int | None, str]] = []
    try:
        if system == "Windows":
            ps_cmd = (
                "Get-CimInstance Win32_Process | "
                "Where-Object { $_.CommandLine -like '*--user-data-dir=*' } | "
                "ForEach-Object { \"$($_.ProcessId)`t$($_.CommandLine)\" }"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=6,
                stdin=subprocess.DEVNULL,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    if "\t" in line:
                        pid_s, cmd = line.split("\t", 1)
                        pid = int(pid_s) if pid_s.strip().isdigit() else None
                        rows.append((pid, cmd))
        else:
            proc = subprocess.run(
                ["ps", "-axo", "pid=,command="],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                stdin=subprocess.DEVNULL,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    stripped = line.strip()
                    if not stripped:
                        continue
                    parts = stripped.split(None, 1)
                    if len(parts) == 2 and parts[0].isdigit():
                        rows.append((int(parts[0]), parts[1]))
    except Exception:
        pass
    return rows


def find_profile_pid_and_port(profile_dir: Path) -> tuple[int | None, int | None]:
    target_norm = _norm_path_str(str(profile_dir))
    target_raw = str(profile_dir)
    found_pid: int | None = None
    found_port: int | None = None
    for pid, cmd in _list_browser_processes():
        if "--type=" in cmd:
            continue
        if f"--user-data-dir={target_raw}" in cmd or f"--user-data-dir={str(profile_dir.resolve())}" in cmd:
            found_pid = found_pid or pid
            m = re.search(r"--remote-debugging-port=(\d+)", cmd)
            if m and found_port is None:
                found_port = int(m.group(1))
        elif os.name == "nt" and "--user-data-dir=" in cmd:
            m_dir = re.search(r'--user-data-dir=(?:"([^"]+)"|(\S+))', cmd)
            if m_dir:
                val = m_dir.group(1) or m_dir.group(2)
                if _norm_path_str(val) == target_norm:
                    found_pid = found_pid or pid
                    m_port = re.search(r"--remote-debugging-port=(\d+)", cmd)
                    if m_port and found_port is None:
                        found_port = int(m_port.group(1))
    return found_pid, found_port


def find_existing_managed_port(state_file: Path, profile_dir: Path) -> int | None:
    target_norm = _norm_path_str(str(profile_dir))
    if state_file.is_file():
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
            recorded_port = data.get("port")
            recorded_profile = str(data.get("profile_dir", ""))
            if (
                isinstance(recorded_port, int)
                and recorded_profile
                and _norm_path_str(recorded_profile) == target_norm
                and cdp_is_ready(recorded_port)
            ):
                return recorded_port
        except Exception:
            pass

    _, proc_port = find_profile_pid_and_port(profile_dir)
    if proc_port and cdp_is_ready(proc_port):
        return proc_port
    return None


def pick_free_port(requested_port: int, explicit: bool) -> int:
    if not port_is_listening(requested_port):
        return requested_port
    if explicit:
        raise RuntimeError(f"Requested port 127.0.0.1:{requested_port} is already in use.")
    for candidate in PORT_RANGE:
        if not port_is_listening(candidate):
            return candidate
    raise RuntimeError(
        f"No free CDP port found in range {PORT_RANGE.start}-{PORT_RANGE.stop - 1}."
    )


def open_url_via_cdp(port: int, url: str) -> dict[str, Any]:
    encoded = urllib.parse.quote(url, safe=":/?&=%#+-_.~")
    for method in ("PUT", "GET"):
        try:
            return cdp_get_json(port, f"/json/new?{encoded}", method=method, timeout=5.0)
        except Exception:
            continue
    return {}


def launch_detached(browser_bin: str, args: list[str], log_file: Path) -> int | None:
    system = platform.system()
    if system == "Darwin" and ".app/Contents/MacOS/" in browser_bin and shutil.which("open"):
        app_bundle = browser_bin.split("/Contents/MacOS/", 1)[0]
        subprocess.run(
            ["open", "-na", app_bundle, "--args", *args],
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return None

    log_file.parent.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        no_breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
        kwargs["creationflags"] = detached | new_group
        try:
            with open(log_file, "ab") as log_fp:
                proc = subprocess.Popen(
                    [browser_bin, *args],
                    stdout=log_fp,
                    stderr=log_fp,
                    creationflags=detached | new_group | no_breakaway,
                    stdin=subprocess.DEVNULL,
                    close_fds=True,
                )
            return proc.pid
        except OSError:
            pass
    else:
        kwargs["start_new_session"] = True

    with open(log_file, "ab") as log_fp:
        proc = subprocess.Popen(
            [browser_bin, *args],
            stdout=log_fp,
            stderr=log_fp,
            **kwargs,
        )
    return proc.pid


def write_state_file(
    state_file: Path,
    port: int,
    pid: int | None,
    browser_bin: str,
    profile_dir: Path,
    initial_url: str,
) -> dict[str, Any]:
    ver = cdp_get_json(port, "/json/version", timeout=3.0)
    state: dict[str, Any] = {
        "port": port,
        "cdp_http": f"http://127.0.0.1:{port}",
        "cdp_ws": ver.get("webSocketDebuggerUrl", ""),
        "browser": ver.get("Browser", ""),
        "browser_bin": browser_bin,
        "pid": pid,
        "profile_dir": str(profile_dir),
        "initial_url": initial_url,
        "platform": platform.system(),
        "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return state


def collect_status(port: int, profile_dir: Path, state_file: Path, mode: str) -> dict[str, Any]:
    ver = cdp_get_json(port, "/json/version", timeout=3.0)
    targets = cdp_get_json(port, "/json/list", timeout=3.0)
    pages = [
        {"id": t.get("id", ""), "title": t.get("title", ""), "url": t.get("url", "")}
        for t in (targets if isinstance(targets, list) else [])
        if t.get("type") == "page"
    ]
    return {
        "status": mode,
        "platform": platform.system(),
        "browser": ver.get("Browser", "unknown"),
        "cdp_http": f"http://127.0.0.1:{port}",
        "cdp_ws": ver.get("webSocketDebuggerUrl", ""),
        "port": port,
        "profile_dir": str(profile_dir),
        "state_file": str(state_file),
        "open_pages": len(pages),
        "pages": pages,
    }


def print_status(info: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return
    print(f"status: {info['status']}")
    print(f"platform: {info.get('platform', platform.system())}")
    if info.get("browser"):
        print(f"browser: {info['browser']}")
    if info.get("cdp_http"):
        print(f"cdp_http: {info['cdp_http']}")
    if info.get("cdp_ws"):
        print(f"cdp_ws: {info['cdp_ws']}")
    print(f"profile_dir: {info['profile_dir']}")
    print(f"state_file: {info['state_file']}")
    if "pages" in info:
        print(f"open_pages: {len(info['pages'])}")
        for idx, p in enumerate(info["pages"], 1):
            print(f"  [{idx}] {p['title']!r} -> {p['url']}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Cross-platform launcher for the persistent managed Chromium browser "
            "(macOS / Linux / Windows, zero external dependencies)."
        )
    )
    parser.add_argument("--url", default=os.environ.get("MANAGED_BROWSER_URL", DEFAULT_URL))
    parser.add_argument(
        "--nwafu",
        action="store_true",
        help="Open NWAFU institutional Chaoxing login (fid=2298)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Local CDP port on 127.0.0.1 (default: 9222, auto-selects 9222..9239 if busy)",
    )
    parser.add_argument(
        "--profile",
        default=str(_default_profile_dir()),
        help="Dedicated user-data-dir (default: ~/.nwafu-db-practicum/chrome-profile)",
    )
    parser.add_argument(
        "--state-file",
        default=str(_default_state_file()),
        help="State file path (default: ~/.nwafu-db-practicum/browser-state.json)",
    )
    parser.add_argument(
        "--browser",
        default=None,
        help="Explicit browser executable path",
    )
    parser.add_argument(
        "--open-tab",
        action="store_true",
        help="If the managed browser is already running, open --url in a new tab",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Check status without launching a browser",
    )
    parser.add_argument(
        "--wait-seconds",
        type=float,
        default=DEFAULT_WAIT_SECONDS,
        help="Max seconds to wait for CDP readiness (default: 15)",
    )
    parser.add_argument("--json", action="store_true", help="Output JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError, ValueError):
                pass
    parser = build_parser()
    args = parser.parse_args(argv)

    profile_dir = Path(args.profile).expanduser()
    state_file = Path(args.state_file).expanduser()
    log_file = _default_log_file()
    url = NWAFU_LOGIN_URL if args.nwafu else args.url

    env_port = os.environ.get("MANAGED_BROWSER_PORT", "").strip()
    port_explicit = args.port is not None
    requested_port = args.port if port_explicit else (int(env_port) if env_port.isdigit() else DEFAULT_PORT)

    if args.status:
        existing_port = find_existing_managed_port(state_file, profile_dir)
        if existing_port is not None:
            print_status(collect_status(existing_port, profile_dir, state_file, "running"), args.json)
            return 0
        browser_found: str | None = None
        try:
            browser_found = detect_browser(args.browser)
        except RuntimeError:
            pass
        info: dict[str, Any] = {
            "status": "not_running",
            "platform": platform.system(),
            "detected_browser": browser_found,
            "profile_dir": str(profile_dir),
            "state_file": str(state_file),
        }
        print_status(info, args.json)
        return 1

    try:
        browser_bin = detect_browser(args.browser)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    existing_port = find_existing_managed_port(state_file, profile_dir)
    if existing_port is not None:
        if args.open_tab:
            open_url_via_cdp(existing_port, url)
            time.sleep(0.8)
        proc_pid, _ = find_profile_pid_and_port(profile_dir)
        write_state_file(state_file, existing_port, proc_pid, browser_bin, profile_dir, url)
        print_status(collect_status(existing_port, profile_dir, state_file, "already_running"), args.json)
        return 0

    try:
        port = pick_free_port(requested_port, explicit=port_explicit)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    profile_dir.mkdir(parents=True, exist_ok=True)
    state_file.parent.mkdir(parents=True, exist_ok=True)

    chrome_args = [
        "--remote-debugging-address=127.0.0.1",
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-session-crashed-bubble",
        "--new-window",
        url,
    ]

    try:
        pid = launch_detached(browser_bin, chrome_args, log_file)
    except Exception as exc:
        print(f"Error: failed to launch browser ({browser_bin}): {exc}", file=sys.stderr)
        return 1

    deadline = time.monotonic() + max(1.0, args.wait_seconds)
    ready = False
    while time.monotonic() < deadline:
        if cdp_is_ready(port):
            ready = True
            break
        time.sleep(0.4)

    if not ready:
        print(
            f"Error: browser launch requested but CDP on 127.0.0.1:{port} "
            f"did not become ready within {args.wait_seconds:.0f}s.",
            file=sys.stderr,
        )
        print(f"Check log (non-macOS launch): {log_file}", file=sys.stderr)
        return 1

    if pid is None:
        pid, _ = find_profile_pid_and_port(profile_dir)

    # Give the initial page a brief moment to redirect and load title.
    for _ in range(10):
        try:
            targets = cdp_get_json(port, "/json/list", timeout=2.0)
            pages = [t for t in targets if t.get("type") == "page"]
            if any(
                t.get("url")
                and t.get("url") != "about:blank"
                and t.get("title")
                and t.get("title") != t.get("url")
                for t in pages
            ):
                break
        except Exception:
            pass
        time.sleep(0.4)

    write_state_file(state_file, port, pid, browser_bin, profile_dir, url)
    print_status(collect_status(port, profile_dir, state_file, "launched"), args.json)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
