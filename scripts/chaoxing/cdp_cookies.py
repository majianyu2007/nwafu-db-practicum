#!/usr/bin/env python3
"""Cookie management & Chrome DevTools Protocol (CDP) extractor for Chaoxing.

Zero external dependencies (Python 3.10+ stdlib only):
- Connects to a running Chromium/Chrome remote debugging endpoint (e.g.
  http://127.0.0.1:9222) over a minimal RFC 6455 WebSocket client.
- Calls `Storage.getCookies` (falling back to `Network.getAllCookies`) to
  extract `.chaoxing.com` session cookies without touching user passwords.
- Persists cookies locally with 0600 permissions, and also supports importing
  from JSON, Netscape cookies.txt, or raw `Cookie:` header strings.
"""

from __future__ import annotations

import base64
import http.cookiejar
import json
import os
import socket
import struct
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_STATE_DIR = Path.home() / ".nwafu-db-practicum"
DEFAULT_BROWSER_STATE_PATH = Path(
    os.environ.get("NWAFU_BROWSER_STATE_FILE", str(DEFAULT_STATE_DIR / "browser-state.json"))
)
DEFAULT_CDP_URL = "http://127.0.0.1:9222"
DEFAULT_COOKIES_PATH = Path(
    os.environ.get(
        "CHAOXING_COOKIES_FILE",
        str(DEFAULT_STATE_DIR / "chaoxing-cookies.json"),
    )
)
CHAOXING_DOMAIN_SUFFIX = "chaoxing.com"
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def resolve_cdp_url(cdp_url: str | None = None) -> str:
    """Resolve CDP HTTP endpoint from explicit arg, env var, browser-state.json, or default."""
    if cdp_url:
        return cdp_url.rstrip("/")
    env_url = os.environ.get("NWAFU_CDP_URL", "").strip()
    if env_url:
        return env_url.rstrip("/")
    if DEFAULT_BROWSER_STATE_PATH.exists():
        try:
            state = json.loads(DEFAULT_BROWSER_STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(state, dict):
                if state.get("cdp_http"):
                    return str(state["cdp_http"]).rstrip("/")
                if state.get("port"):
                    return f"http://127.0.0.1:{int(state['port'])}"
        except Exception:
            pass
    return DEFAULT_CDP_URL


class CDPError(RuntimeError):
    """Raised when communicating with the managed browser over CDP fails."""


class _MinimalWebSocket:
    """Minimal RFC 6455 text WebSocket client for local ws:// CDP endpoints."""

    def __init__(self, ws_url: str, timeout: float = 10.0) -> None:
        parsed = urllib.parse.urlparse(ws_url)
        if parsed.scheme != "ws":
            raise CDPError(f"Unsupported WebSocket scheme for local CDP: {ws_url}")
        host = parsed.hostname or "127.0.0.1"
        if host not in _LOCAL_HOSTS:
            raise CDPError(f"Refusing non-local CDP WebSocket host: {host}")
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.settimeout(timeout)
        self._buf = bytearray()
        self._handshake(host, port, path)

    def _handshake(self, host: str, port: int, path: str) -> None:
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n"
            f"\r\n"
        )
        self._sock.sendall(req.encode("ascii"))

        while b"\r\n\r\n" not in self._buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise CDPError("CDP WebSocket closed during handshake")
            self._buf.extend(chunk)

        sep = self._buf.index(b"\r\n\r\n")
        header_bytes = bytes(self._buf[:sep])
        del self._buf[: sep + 4]

        status_line = header_bytes.split(b"\r\n", 1)[0].decode("latin1", errors="replace")
        if "101" not in status_line:
            raise CDPError(f"CDP WebSocket handshake rejected: {status_line}")

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise CDPError("CDP WebSocket closed unexpectedly")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        header = bytearray()
        header.append(0x80 | (opcode & 0x0F))
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))

        mask = os.urandom(4)
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def recv_text(self) -> str:
        fragments: list[bytes] = []
        while True:
            b1, b2 = self._recv_exact(2)
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]

            mask_key = self._recv_exact(4) if masked else b""
            payload = self._recv_exact(length)
            if masked:
                payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))

            if opcode == 0x8:  # Close
                raise CDPError("CDP WebSocket closed by browser")
            if opcode == 0x9:  # Ping -> Pong
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:  # Pong
                continue
            if opcode in (0x0, 0x1, 0x2):
                fragments.append(payload)
                if fin:
                    return b"".join(fragments).decode("utf-8", errors="replace")

    def close(self) -> None:
        try:
            self._send_frame(0x8, b"")
        except Exception:
            pass
        try:
            self._sock.close()
        except Exception:
            pass

    def __enter__(self) -> "_MinimalWebSocket":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


def _http_get_json(url: str, timeout: float = 5.0) -> Any:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        raise CDPError(f"Failed to reach CDP endpoint {url}: {exc}") from exc


def _cdp_call(ws_url: str, method: str, params: dict[str, Any] | None = None, timeout: float = 10.0) -> dict[str, Any]:
    req_id = 1
    payload: dict[str, Any] = {"id": req_id, "method": method}
    if params:
        payload["params"] = params

    with _MinimalWebSocket(ws_url, timeout=timeout) as ws:
        ws.send_text(json.dumps(payload))
        for _ in range(50):
            raw = ws.recv_text()
            msg = json.loads(raw)
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise CDPError(f"CDP {method} error: {msg['error']}")
                return msg.get("result", {})
    raise CDPError(f"Timed out waiting for CDP response to {method}")


def _is_chaoxing_domain(domain: str) -> bool:
    d = domain.lstrip(".").lower()
    return d == CHAOXING_DOMAIN_SUFFIX or d.endswith("." + CHAOXING_DOMAIN_SUFFIX)


def extract_cookies_from_cdp(
    cdp_url: str | None = None,
    chaoxing_only: bool = True,
    timeout: float = 8.0,
) -> list[dict[str, Any]]:
    """Extract cookies from a running managed browser via CDP.

    Tries browser-level `Storage.getCookies` first (reads all cookies across
    every Chaoxing subdomain, including HttpOnly), then falls back to a page
    target's `Network.getAllCookies`.
    """
    base = resolve_cdp_url(cdp_url)
    errors: list[str] = []

    # 1) Browser-level WebSocket -> Storage.getCookies
    try:
        ver = _http_get_json(f"{base}/json/version", timeout=timeout)
        browser_ws = ver.get("webSocketDebuggerUrl")
        if browser_ws:
            res = _cdp_call(browser_ws, "Storage.getCookies", timeout=timeout)
            cookies = res.get("cookies", [])
            if chaoxing_only:
                cookies = [c for c in cookies if _is_chaoxing_domain(str(c.get("domain", "")))]
            return cookies
    except Exception as exc:
        errors.append(f"browser Storage.getCookies: {exc}")

    # 2) Page target WebSocket -> Network.getAllCookies / Storage.getCookies
    try:
        targets = _http_get_json(f"{base}/json/list", timeout=timeout)
        page_targets = [
            t for t in targets
            if t.get("type") == "page" and t.get("webSocketDebuggerUrl")
        ]
        # Prefer a Chaoxing tab if open
        page_targets.sort(
            key=lambda t: (0 if "chaoxing.com" in str(t.get("url", "")) else 1)
        )
        for target in page_targets[:3]:
            ws_url = target["webSocketDebuggerUrl"]
            for method in ("Network.getAllCookies", "Storage.getCookies"):
                try:
                    res = _cdp_call(ws_url, method, timeout=timeout)
                    cookies = res.get("cookies", [])
                    if chaoxing_only:
                        cookies = [c for c in cookies if _is_chaoxing_domain(str(c.get("domain", "")))]
                    return cookies
                except Exception as exc:
                    errors.append(f"page {method}: {exc}")
    except Exception as exc:
        errors.append(f"/json/list: {exc}")

    raise CDPError("Could not extract cookies via CDP: " + " | ".join(errors))


def normalize_cookie_dict(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize a cookie entry from CDP or JSON export."""
    domain = str(raw.get("domain") or ".chaoxing.com")
    expires_val = raw.get("expires", raw.get("expirationDate"))
    expires: int | None
    if expires_val is None:
        expires = None
    else:
        try:
            num = float(expires_val)
            expires = int(num) if num > 0 else None
        except (TypeError, ValueError):
            expires = None

    return {
        "name": str(raw.get("name", "")),
        "value": str(raw.get("value", "")),
        "domain": domain,
        "path": str(raw.get("path") or "/"),
        "secure": bool(raw.get("secure", False)),
        "httpOnly": bool(raw.get("httpOnly", False)),
        "expires": expires,
    }


def save_cookies_json(cookies: list[dict[str, Any]], path: Path = DEFAULT_COOKIES_PATH) -> Path:
    """Save normalized cookies to disk with 0600 permissions."""
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = [normalize_cookie_dict(c) for c in cookies if c.get("name")]
    payload = {
        "source": "nwafu-db-practicum-chaoxing",
        "count": len(normalized),
        "cookies": normalized,
    }
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp_path, 0o600)
    except OSError:
        pass
    tmp_path.replace(path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def load_cookies_json(path: Path = DEFAULT_COOKIES_PATH) -> list[dict[str, Any]]:
    """Load cookies from a JSON file (either {cookies:[...]} or a raw list)."""
    path = Path(path).expanduser()
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and isinstance(data.get("cookies"), list):
        raw_list = data["cookies"]
    elif isinstance(data, list):
        raw_list = data
    elif isinstance(data, dict):
        # Simple {name: value} mapping
        raw_list = [
            {"name": k, "value": str(v), "domain": ".chaoxing.com", "path": "/"}
            for k, v in data.items()
        ]
    else:
        raise ValueError(f"Unrecognized cookie JSON format in {path}")
    return [normalize_cookie_dict(c) for c in raw_list if isinstance(c, dict) and c.get("name")]


def parse_netscape_cookies(text: str) -> list[dict[str, Any]]:
    """Parse a Netscape/Mozilla cookies.txt file into normalized dicts."""
    cookies: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_") :]
            http_only = True
        elif line.startswith("#"):
            continue
        else:
            http_only = False
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain, _flag, path, secure_s, exp_s, name, value = parts[:7]
        if not _is_chaoxing_domain(domain):
            continue
        cookies.append(
            normalize_cookie_dict(
                {
                    "name": name,
                    "value": value,
                    "domain": domain,
                    "path": path,
                    "secure": secure_s.upper() == "TRUE",
                    "httpOnly": http_only,
                    "expires": exp_s,
                }
            )
        )
    return cookies


def parse_cookie_header(header: str, domain: str = ".chaoxing.com") -> list[dict[str, Any]]:
    """Parse a raw `Cookie: a=1; b=2` header string into normalized dicts."""
    s = header.strip()
    if s.lower().startswith("cookie:"):
        s = s.split(":", 1)[1].strip()
    cookies: list[dict[str, Any]] = []
    for chunk in s.split(";"):
        chunk = chunk.strip()
        if "=" not in chunk:
            continue
        name, value = chunk.split("=", 1)
        name = name.strip()
        if name:
            cookies.append(
                normalize_cookie_dict(
                    {"name": name, "value": value.strip(), "domain": domain, "path": "/"}
                )
            )
    return cookies


def populate_cookiejar(jar: http.cookiejar.CookieJar, cookies: list[dict[str, Any]]) -> int:
    """Populate a stdlib CookieJar from normalized cookie dicts."""
    count = 0
    for item in cookies:
        c = normalize_cookie_dict(item)
        if not c["name"]:
            continue
        domain = c["domain"]
        expires = c["expires"]
        cookie_obj = http.cookiejar.Cookie(
            version=0,
            name=c["name"],
            value=c["value"],
            port=None,
            port_specified=False,
            domain=domain,
            domain_specified=bool(domain),
            domain_initial_dot=domain.startswith("."),
            path=c["path"],
            path_specified=True,
            secure=c["secure"],
            expires=expires,
            discard=(expires is None),
            comment=None,
            comment_url=None,
            rest={"HttpOnly": None} if c["httpOnly"] else {},
            rfc2109=False,
        )
        jar.set_cookie(cookie_obj)
        count += 1
    return count


def dump_cookiejar(jar: http.cookiejar.CookieJar, chaoxing_only: bool = True) -> list[dict[str, Any]]:
    """Serialize a stdlib CookieJar back to normalized cookie dicts."""
    out: list[dict[str, Any]] = []
    for cookie in jar:
        if chaoxing_only and not _is_chaoxing_domain(cookie.domain):
            continue
        out.append(
            {
                "name": cookie.name,
                "value": cookie.value or "",
                "domain": cookie.domain,
                "path": cookie.path or "/",
                "secure": bool(cookie.secure),
                "httpOnly": "HttpOnly" in getattr(cookie, "_rest", {}),
                "expires": int(cookie.expires) if cookie.expires and cookie.expires > 0 else None,
            }
        )
    return out
