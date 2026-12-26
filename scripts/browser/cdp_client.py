#!/usr/bin/env python3
"""Zero-dependency Chrome DevTools Protocol (CDP) controller for the managed browser.

Connects only to localhost (127.0.0.1) CDP exposed by launch_managed_browser.sh.
Never bypasses login gates or CAPTCHAs; intended for inspecting tabs, reading page
content, taking screenshots, and exporting authenticated session cookies after the
user logs in manually.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import socket
import struct
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

DEFAULT_STATE_FILE = os.path.expanduser("~/.nwafu-db-practicum/browser-state.json")
DEFAULT_PORT = 9222
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class CDPError(RuntimeError):
    """Raised when a CDP HTTP or WebSocket call fails."""


def resolve_port(explicit_port: int | None = None) -> int:
    if explicit_port is not None:
        return explicit_port
    env_port = os.environ.get("MANAGED_BROWSER_PORT")
    if env_port and env_port.isdigit():
        return int(env_port)
    state_file = os.environ.get("MANAGED_BROWSER_STATE_FILE", DEFAULT_STATE_FILE)
    if os.path.isfile(state_file):
        try:
            with open(state_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data.get("port"), int):
                return data["port"]
        except (OSError, ValueError):
            pass
    return DEFAULT_PORT


def http_json(port: int, path: str, method: str = "GET", timeout: float = 5.0) -> Any:
    url = f"http://127.0.0.1:{port}{path}"
    req = urllib.request.Request(url, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.URLError as exc:
        raise CDPError(
            f"Cannot reach CDP endpoint at http://127.0.0.1:{port} ({exc}). "
            "Run scripts/browser/launch_managed_browser.sh first."
        ) from exc


def get_version(port: int) -> dict[str, Any]:
    return http_json(port, "/json/version")


def get_targets(port: int) -> list[dict[str, Any]]:
    data = http_json(port, "/json/list")
    return data if isinstance(data, list) else []


def get_page_tabs(port: int) -> list[dict[str, Any]]:
    return [t for t in get_targets(port) if t.get("type") == "page"]


def select_tab(
    port: int, target_id: str | None = None, match: str | None = None
) -> dict[str, Any]:
    tabs = get_page_tabs(port)
    if not tabs:
        raise CDPError(f"No open page tabs found on 127.0.0.1:{port}")
    if target_id:
        for tab in tabs:
            if tab.get("id") == target_id or tab.get("id", "").startswith(target_id):
                return tab
        raise CDPError(f"No page tab matches target id: {target_id}")
    if match:
        needle = match.lower()
        for tab in tabs:
            hay = f"{tab.get('title', '')} {tab.get('url', '')}".lower()
            if needle in hay:
                return tab
        raise CDPError(f"No page tab matches substring: {match}")
    # Prefer a Chaoxing tab if present; otherwise return the first page tab
    for tab in tabs:
        if "chaoxing.com" in tab.get("url", "").lower():
            return tab
    return tabs[0]


class SimpleWebSocket:
    """Minimal RFC 6455 client over localhost TCP for Chrome DevTools Protocol."""

    def __init__(self, ws_url: str, timeout: float = 15.0) -> None:
        parsed = urllib.parse.urlparse(ws_url)
        if parsed.scheme != "ws":
            raise CDPError(f"Unsupported WebSocket scheme: {ws_url}")
        host = parsed.hostname or "127.0.0.1"
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise CDPError(f"Refusing non-local CDP WebSocket host: {host}")
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        self._buf = bytearray()

        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n"
            f"\r\n"
        )
        self.sock.sendall(request.encode("ascii"))

        header_bytes = self._read_until(b"\r\n\r\n")
        header_text = header_bytes.decode("iso-8859-1")
        status_line = header_text.split("\r\n", 1)[0]
        if "101" not in status_line:
            self.close()
            raise CDPError(f"WebSocket handshake failed: {status_line}")

        expected_accept = base64.b64encode(
            hashlib.sha1((key + WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        if expected_accept not in header_text:
            self.close()
            raise CDPError("Invalid Sec-WebSocket-Accept from CDP server")

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise CDPError("CDP WebSocket closed unexpectedly")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _read_until(self, marker: bytes) -> bytes:
        while True:
            idx = self._buf.find(marker)
            if idx != -1:
                end = idx + len(marker)
                out = bytes(self._buf[:end])
                del self._buf[:end]
                return out
            chunk = self.sock.recv(4096)
            if not chunk:
                raise CDPError("CDP WebSocket closed during handshake")
            self._buf.extend(chunk)

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        mask = os.urandom(4)
        header = bytearray([0x80 | (opcode & 0x0F)])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < (1 << 16):
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def recv_text(self) -> str:
        fragments: list[bytes] = []
        while True:
            b1, b2 = self._read_exact(2)
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]
            mask_key = self._read_exact(4) if masked else b""
            payload = self._read_exact(length)
            if masked:
                payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))

            if opcode == 0x8:  # close
                raise CDPError("CDP WebSocket closed by browser")
            if opcode == 0x9:  # ping -> pong
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:  # pong
                continue
            fragments.append(payload)
            if fin:
                return b"".join(fragments).decode("utf-8")

    def close(self) -> None:
        try:
            self._send_frame(0x8, b"")
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass

    def __enter__(self) -> "SimpleWebSocket":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


class CDPSession:
    """Thin JSON-RPC wrapper over SimpleWebSocket."""

    def __init__(self, ws_url: str, timeout: float = 15.0) -> None:
        self.ws = SimpleWebSocket(ws_url, timeout=timeout)
        self._next_id = 1

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        msg_id = self._next_id
        self._next_id += 1
        req: dict[str, Any] = {"id": msg_id, "method": method}
        if params:
            req["params"] = params
        self.ws.send_text(json.dumps(req))
        while True:
            data = json.loads(self.ws.recv_text())
            if data.get("id") == msg_id:
                if "error" in data:
                    raise CDPError(f"CDP {method} error: {data['error']}")
                return data.get("result", {})

    def close(self) -> None:
        self.ws.close()

    def __enter__(self) -> "CDPSession":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


def cmd_status(args: argparse.Namespace) -> int:
    port = resolve_port(args.port)
    ver = get_version(port)
    tabs = get_page_tabs(port)
    payload = {
        "port": port,
        "cdp_http": f"http://127.0.0.1:{port}",
        "browser": ver.get("Browser", ""),
        "protocol_version": ver.get("Protocol-Version", ""),
        "webSocketDebuggerUrl": ver.get("webSocketDebuggerUrl", ""),
        "pages": [
            {"id": t.get("id"), "title": t.get("title"), "url": t.get("url")}
            for t in tabs
        ],
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"Browser:  {payload['browser']}")
        print(f"CDP HTTP: {payload['cdp_http']}")
        print(f"CDP WS:   {payload['webSocketDebuggerUrl']}")
        print(f"Pages ({len(payload['pages'])}):")
        for idx, p in enumerate(payload["pages"], 1):
            print(f"  [{idx}] {p['id'][:8]}  {p['title']!r} -> {p['url']}")
    return 0


def cmd_tabs(args: argparse.Namespace) -> int:
    port = resolve_port(args.port)
    tabs = [
        {"id": t.get("id"), "title": t.get("title"), "url": t.get("url")}
        for t in get_page_tabs(port)
    ]
    if args.json:
        print(json.dumps(tabs, ensure_ascii=False, indent=2))
    else:
        for idx, t in enumerate(tabs, 1):
            print(f"[{idx}] {t['id']}  {t['title']!r}  {t['url']}")
    return 0


def cmd_open(args: argparse.Namespace) -> int:
    port = resolve_port(args.port)
    tab: dict[str, Any]
    try:
        # Prefer browser-level Target.createTarget so '&' and query params survive verbatim.
        ver = get_version(port)
        with CDPSession(ver["webSocketDebuggerUrl"]) as cdp:
            res = cdp.call("Target.createTarget", {"url": args.url})
            tab = {"id": res.get("targetId"), "url": args.url}
    except CDPError:
        encoded = urllib.parse.quote(args.url, safe="")
        tab = http_json(port, f"/json/new?{encoded}", method="PUT")
    print(json.dumps(tab, ensure_ascii=False, indent=2))
    return 0


def cmd_navigate(args: argparse.Namespace) -> int:
    port = resolve_port(args.port)
    tab = select_tab(port, target_id=args.target, match=args.match)
    with CDPSession(tab["webSocketDebuggerUrl"]) as cdp:
        res = cdp.call("Page.navigate", {"url": args.url})
    print(json.dumps({"target_id": tab["id"], "result": res}, ensure_ascii=False, indent=2))
    return 0


def cmd_cookies(args: argparse.Namespace) -> int:
    port = resolve_port(args.port)
    cookies: list[dict[str, Any]] = []
    # Try browser-level Storage.getCookies first; fall back to page-level Network.getAllCookies
    try:
        ver = get_version(port)
        with CDPSession(ver["webSocketDebuggerUrl"]) as cdp:
            res = cdp.call("Storage.getCookies")
            cookies = res.get("cookies", [])
    except CDPError:
        tab = select_tab(port, target_id=args.target, match=args.match)
        with CDPSession(tab["webSocketDebuggerUrl"]) as cdp:
            res = cdp.call("Network.getAllCookies")
            cookies = res.get("cookies", [])

    if args.domain:
        needle = args.domain.lower().lstrip(".")
        cookies = [
            c
            for c in cookies
            if needle in c.get("domain", "").lower().lstrip(".")
        ]

    if args.format == "json":
        print(json.dumps(cookies, ensure_ascii=False, indent=2))
    elif args.format == "header":
        # Deduplicate by cookie name (prefer more specific/later cookie)
        dedup: dict[str, str] = {}
        for c in cookies:
            dedup[c["name"]] = c.get("value", "")
        print("; ".join(f"{k}={v}" for k, v in dedup.items()))
    elif args.format == "netscape":
        print("# Netscape HTTP Cookie File")
        for c in cookies:
            domain = c.get("domain", "")
            include_sub = "TRUE" if domain.startswith(".") else "FALSE"
            path = c.get("path", "/")
            secure = "TRUE" if c.get("secure") else "FALSE"
            expires = int(c.get("expires", 0) or 0)
            if expires < 0:
                expires = 0
            print(
                f"{domain}\t{include_sub}\t{path}\t{secure}\t{expires}\t"
                f"{c.get('name', '')}\t{c.get('value', '')}"
            )
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    port = resolve_port(args.port)
    tab = select_tab(port, target_id=args.target, match=args.match)
    with CDPSession(tab["webSocketDebuggerUrl"]) as cdp:
        res = cdp.call(
            "Runtime.evaluate",
            {
                "expression": args.expression,
                "returnByValue": True,
                "awaitPromise": True,
            },
        )
    if "exceptionDetails" in res:
        raise CDPError(f"JS exception: {res['exceptionDetails']}")
    val = res.get("result", {}).get("value")
    if isinstance(val, (dict, list)):
        print(json.dumps(val, ensure_ascii=False, indent=2))
    else:
        print("" if val is None else val)
    return 0


def cmd_text(args: argparse.Namespace) -> int:
    port = resolve_port(args.port)
    tab = select_tab(port, target_id=args.target, match=args.match)
    expr = (
        "({title: document.title, url: location.href, "
        f"text: (document.body ? document.body.innerText : '').slice(0, {int(args.max_chars)})}})"
    )
    with CDPSession(tab["webSocketDebuggerUrl"]) as cdp:
        res = cdp.call(
            "Runtime.evaluate",
            {"expression": expr, "returnByValue": True, "awaitPromise": True},
        )
    data = res.get("result", {}).get("value", {})
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(f"Title: {data.get('title', '')}")
        print(f"URL:   {data.get('url', '')}")
        print("---")
        print(data.get("text", ""))
    return 0


def cmd_screenshot(args: argparse.Namespace) -> int:
    port = resolve_port(args.port)
    tab = select_tab(port, target_id=args.target, match=args.match)
    params: dict[str, Any] = {"format": "png"}
    if args.full_page:
        params["captureBeyondViewport"] = True
    with CDPSession(tab["webSocketDebuggerUrl"]) as cdp:
        res = cdp.call("Page.captureScreenshot", params)
    raw = base64.b64decode(res["data"])
    out_dir = os.path.dirname(os.path.abspath(args.output))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(args.output, "wb") as f:
        f.write(raw)
    print(f"Saved screenshot ({len(raw)} bytes) to {args.output}")
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    port = resolve_port(args.port)
    ver = get_version(port)
    with CDPSession(ver["webSocketDebuggerUrl"]) as cdp:
        try:
            cdp.call("Browser.close")
        except CDPError:
            pass
    print(f"Sent Browser.close to managed browser on 127.0.0.1:{port}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Control the persistent managed Chrome browser over local CDP."
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="CDP port on 127.0.0.1 (auto-read from ~/.nwafu-db-practicum/browser-state.json if omitted)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Show browser version, CDP endpoint, and open tabs")
    p_status.add_argument("--json", action="store_true", help="Output JSON")
    p_status.set_defaults(func=cmd_status)

    p_tabs = sub.add_parser("tabs", help="List open page tabs")
    p_tabs.add_argument("--json", action="store_true", help="Output JSON")
    p_tabs.set_defaults(func=cmd_tabs)

    p_open = sub.add_parser("open", help="Open a new tab with the given URL")
    p_open.add_argument("url", help="URL to open")
    p_open.set_defaults(func=cmd_open)

    p_nav = sub.add_parser("navigate", help="Navigate an existing tab to a URL")
    p_nav.add_argument("url", help="Destination URL")
    p_nav.add_argument("--target", help="Target ID prefix")
    p_nav.add_argument("--match", help="Substring to match tab title or URL")
    p_nav.set_defaults(func=cmd_navigate)

    p_cookies = sub.add_parser("cookies", help="Export cookies from the live browser session")
    p_cookies.add_argument("--domain", help="Filter cookies by domain substring (e.g. chaoxing.com)")
    p_cookies.add_argument(
        "--format",
        choices=("json", "header", "netscape"),
        default="json",
        help="Output format (default: json)",
    )
    p_cookies.add_argument("--target", help="Target ID prefix (fallback only)")
    p_cookies.add_argument("--match", help="Tab match substring (fallback only)")
    p_cookies.set_defaults(func=cmd_cookies)

    p_eval = sub.add_parser("eval", help="Evaluate a JS expression in a tab")
    p_eval.add_argument("expression", help="JavaScript expression")
    p_eval.add_argument("--target", help="Target ID prefix")
    p_eval.add_argument("--match", help="Substring to match tab title or URL")
    p_eval.set_defaults(func=cmd_eval)

    p_text = sub.add_parser("text", help="Extract title, URL, and visible text of a tab")
    p_text.add_argument("--target", help="Target ID prefix")
    p_text.add_argument("--match", help="Substring to match tab title or URL")
    p_text.add_argument("--max-chars", type=int, default=8000, help="Maximum characters to return")
    p_text.add_argument("--json", action="store_true", help="Output JSON")
    p_text.set_defaults(func=cmd_text)

    p_shot = sub.add_parser("screenshot", help="Capture a PNG screenshot of a tab")
    p_shot.add_argument("output", help="Output PNG file path")
    p_shot.add_argument("--target", help="Target ID prefix")
    p_shot.add_argument("--match", help="Substring to match tab title or URL")
    p_shot.add_argument("--full-page", action="store_true", help="Capture beyond viewport")
    p_shot.set_defaults(func=cmd_screenshot)

    p_stop = sub.add_parser("stop", help="Gracefully close the managed browser via CDP")
    p_stop.set_defaults(func=cmd_stop)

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
    try:
        return args.func(args)
    except CDPError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
