#!/usr/bin/env python3
"""Environment readiness doctor for nwafu-db-practicum.

Pure Python 3 standard library, cross-platform (macOS / Linux / Windows).
Strictly non-destructive and secret-safe: never prints cookies, tokens,
passwords, query strings, or full user home directory paths.
"""

from __future__ import annotations

import argparse
import datetime
import importlib.metadata
import importlib.util
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from core.course_config import load_course_config
from core.io_utils import ensure_utf8_stdio

SKILL_NAME = "nwafu-db-practicum"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

CORE_REPO_FILES = (
    "SKILL.md",
    "README.md",
    "config/course.yaml",
    "scripts/browser/cdp_client.py",
    "scripts/browser/launch_managed_browser.py",
    "scripts/browser/launch_managed_browser.sh",
    "scripts/browser/chaoxing_copilot.py",
    "scripts/chaoxing/cli.py",
    "scripts/chaoxing/client.py",
    "scripts/chaoxing/cdp_cookies.py",
    "scripts/edraw/generate_edraw.py",
    "scripts/edraw/layout_tfd.py",
    "scripts/qa/check_artifacts.py",
    "scripts/render/render_tables.py",
    "scripts/oracle/validate_oracle_sql.py",
    "scripts/oracle/package_sql.py",
    "scripts/ppt/build_pptx.py",
    "scripts/ppt/audit_pptx_quality.py",
    "scripts/ppt/render_pptx_preview.py",
    "scripts/kb/search_kb.py",
    "scripts/practicum.py",
    "scripts/doctor.py",
    "scripts/install.sh",
    "scripts/install.ps1",
    "templates/typst/starter.typ",
    "references/install.md",
    "references/workspace.md",
    "references/orchestration.md",
    "references/kb/README.md",
    "references/practicum-requirements/README.md",
    "references/official-docs/README.md",
    "references/course-notes/README.md",
    "references/textbook/README.md",
    "references/edraw/README.md",
    "references/qa/README.md",
    "references/render/README.md",
    "references/oracle/README.md",
    "references/ppt/README.md",
    "references/typst/guide.md",
    "references/paper/README.md",
    "references/qu-ai-wei/README.md",
)

OPTIONAL_MODULES = (
    ("oracle", "scripts/oracle"),
    ("qa", "scripts/qa"),
    ("render", "scripts/render"),
    ("ppt", "scripts/ppt"),
)

EXPECTED_SCHEMAS = (
    "practicum.schema.json",
    "tfd.schema.json",
    "dfd.schema.json",
    "er.schema.json",
    "dd.schema.json",
    "relations.schema.json",
    "deck.schema.json",
    "project-facts.schema.json",
    "build-manifest.schema.json",
)

HARNESS_REL_PATHS = (
    ("agents", Path(".agents") / "skills" / SKILL_NAME),
    ("antigravity", Path(".gemini") / "config" / "skills" / SKILL_NAME),
    ("claude", Path(".claude") / "skills" / SKILL_NAME),
    ("codex", Path(".codex") / "skills" / SKILL_NAME),
)

TYPST_FONT_PRESETS = {
    "macos": ("Songti SC", "STSong", "PingFang SC", "Heiti SC"),
    "windows": ("SimSun", "Microsoft YaHei", "SimHei"),
    "linux": ("Noto Serif CJK SC", "Noto Sans CJK SC"),
    "source-han": ("Source Han Serif SC", "Source Han Sans SC"),
}

CJK_FONT_KEYWORDS = (
    "songti sc",
    "stsong",
    "pingfang sc",
    "heiti sc",
    "simsun",
    "microsoft yahei",
    "simhei",
    "noto serif cjk sc",
    "noto sans cjk sc",
    "source han serif sc",
    "source han sans sc",
    "kaiti sc",
    "stkaiti",
    "fangsong",
)


def redact_home(path: Path | str | None) -> str | None:
    """Replace the current user's home directory prefix with '~' for clean output."""
    if path is None:
        return None
    raw = str(path)
    if not raw:
        return raw
    try:
        home = str(Path.home().resolve())
    except Exception:
        home = str(Path.home())
    raw_home = str(Path.home())
    for prefix in (home, raw_home):
        if not prefix:
            continue
        if raw == prefix:
            return "~"
        if raw.startswith(prefix + os.sep):
            return "~" + raw[len(prefix) :]
        # Handle POSIX-style separators even on Windows JSON paths
        norm_prefix = prefix.replace("\\", "/")
        norm_raw = raw.replace("\\", "/")
        if norm_raw == norm_prefix:
            return "~"
        if norm_raw.startswith(norm_prefix + "/"):
            return "~" + norm_raw[len(norm_prefix) :]
    return raw


def _format_age(seconds: float) -> str:
    if seconds < 0:
        return "0m"
    if seconds < 60:
        return f"{int(seconds)}s"
    if seconds < 3600:
        return f"{int(seconds // 60)}m"
    if seconds < 86400:
        return f"{seconds / 3600:.1f}h"
    return f"{seconds / 86400:.1f}d"


def check_python() -> dict[str, Any]:
    ver = sys.version_info
    version_str = f"{ver.major}.{ver.minor}.{ver.micro}"
    ok = (ver.major, ver.minor) >= (3, 10)
    return {
        "name": "python",
        "required": True,
        "status": "ok" if ok else "fail",
        "summary": f"Python {version_str} ({platform.system()} {platform.machine()})",
        "details": {
            "version": version_str,
            "os": platform.system(),
            "arch": platform.machine(),
            "executable": redact_home(sys.executable),
            "min_version": "3.10",
        },
        "hint": None if ok else "Install Python 3.10 or newer (pure stdlib, no pip packages required).",
    }


def check_repo(repo_root: Path) -> dict[str, Any]:
    missing = [rel for rel in CORE_REPO_FILES if not (repo_root / rel).exists()]
    optional_present = [name for name, rel in OPTIONAL_MODULES if (repo_root / rel).is_dir()]
    git_dir = repo_root / ".git"
    branch = None
    dirty = None
    if git_dir.exists() and shutil.which("git"):
        try:
            res = subprocess.run(
                ["git", "-C", str(repo_root), "rev-parse", "--abbrev-ref", "HEAD"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
                check=False,
            )
            if res.returncode == 0:
                branch = res.stdout.strip()
        except Exception:
            pass
        try:
            res = subprocess.run(
                ["git", "-C", str(repo_root), "status", "--porcelain"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
                check=False,
            )
            if res.returncode == 0:
                dirty = bool(res.stdout.strip())
        except Exception:
            pass

    ok = len(missing) == 0
    summary = (
        f"Core files complete ({len(CORE_REPO_FILES)}/{len(CORE_REPO_FILES)})"
        if ok
        else f"Missing {len(missing)} core file(s)"
    )
    if branch:
        summary += f", git branch: {branch}"
        if dirty:
            summary += " (uncommitted changes)"

    return {
        "name": "repo",
        "required": True,
        "status": "ok" if ok else "fail",
        "summary": summary,
        "details": {
            "repo_root": redact_home(repo_root),
            "core_files_checked": len(CORE_REPO_FILES),
            "missing": missing,
            "optional_modules_present": optional_present,
            "is_git_repo": git_dir.exists(),
            "git_branch": branch,
            "git_dirty": dirty,
        },
        "hint": (
            None
            if ok
            else f"Restore missing repository files: {', '.join(missing[:5])}"
            + (" ..." if len(missing) > 5 else "")
        ),
    }


def _find_browser_binary() -> str | None:
    env_bin = os.environ.get("MANAGED_BROWSER_BIN", "").strip()
    if env_bin and Path(env_bin).is_file():
        return env_bin

    candidates = [
        # macOS
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    ]

    # Windows standard locations
    for env_key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(env_key)
        if base:
            candidates.extend(
                [
                    str(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe"),
                    str(Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
                    str(Path(base) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe"),
                    str(Path(base) / "Chromium" / "Application" / "chrome.exe"),
                ]
            )

    for path_str in candidates:
        p = Path(path_str)
        if p.is_file() and (os.name == "nt" or os.access(p, os.X_OK)):
            return str(p)

    for cmd in (
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "microsoft-edge",
        "brave-browser",
        "chrome",
        "msedge",
    ):
        found = shutil.which(cmd)
        if found:
            return found

    return None


def _probe_local_cdp(cdp_http: str, timeout: float = 1.0) -> dict[str, Any]:
    parsed = urllib.parse.urlparse(cdp_http)
    if parsed.scheme != "http" or (parsed.hostname or "") not in LOCAL_HOSTS:
        return {"reachable": False, "error": "non-local CDP URL refused"}
    base = cdp_http.rstrip("/")
    try:
        with urllib.request.urlopen(f"{base}/json/version", timeout=timeout) as resp:
            ver = json.loads(resp.read().decode("utf-8"))
        open_pages = None
        try:
            with urllib.request.urlopen(f"{base}/json/list", timeout=timeout) as resp:
                targets = json.loads(resp.read().decode("utf-8"))
            if isinstance(targets, list):
                open_pages = sum(1 for t in targets if isinstance(t, dict) and t.get("type") == "page")
        except Exception:
            pass
        return {
            "reachable": True,
            "browser_product": str(ver.get("Browser", "")) or None,
            "open_pages": open_pages,
        }
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return {"reachable": False, "error": "unreachable"}


def check_browser(skip_network: bool = False) -> dict[str, Any]:
    browser_bin = _find_browser_binary()
    state_dir = Path.home() / ".nwafu-db-practicum"
    state_file = Path(
        os.environ.get("NWAFU_BROWSER_STATE_FILE", str(state_dir / "browser-state.json"))
    )

    state_exists = state_file.is_file()
    cdp_http = None
    port = None
    cdp_status = "not_started"
    cdp_product = None
    open_pages = None

    if state_exists:
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                raw_port = data.get("port")
                if isinstance(raw_port, int) or (isinstance(raw_port, str) and raw_port.isdigit()):
                    port = int(raw_port)
                raw_http = data.get("cdp_http")
                if isinstance(raw_http, str) and raw_http.strip():
                    cdp_http = raw_http.strip().rstrip("/")
                elif port is not None:
                    cdp_http = f"http://127.0.0.1:{port}"
        except Exception:
            cdp_status = "invalid_state_file"

    if cdp_http and not skip_network:
        probe = _probe_local_cdp(cdp_http)
        if probe.get("reachable"):
            cdp_status = "live"
            cdp_product = probe.get("browser_product")
            open_pages = probe.get("open_pages")
        else:
            cdp_status = "stale"
    elif cdp_http and skip_network:
        cdp_status = "unchecked"

    if browser_bin:
        status = "ok"
        label = Path(browser_bin).name
        if cdp_status == "live":
            pages_note = f", {open_pages} page(s)" if open_pages is not None else ""
            summary = f"Found {label}; CDP live on port {port}{pages_note}"
        elif cdp_status == "stale":
            summary = f"Found {label}; saved browser state is stale (not currently running)"
        elif cdp_status == "unchecked":
            summary = f"Found {label}; CDP check skipped"
        else:
            summary = f"Found {label}; managed browser not started yet"
        hint = (
            None
            if cdp_status == "live"
            else "Start when Chaoxing login is needed: bash scripts/browser/launch_managed_browser.sh --nwafu"
        )
    else:
        status = "warn"
        summary = "No Chromium browser (Chrome/Edge/Chromium/Brave) detected"
        hint = (
            "Tier 1: install Chrome/Edge/Brave (or set MANAGED_BROWSER_BIN). "
            "Tier 2 (no Chromium/CDP): use cli.py import-cookies or Clipboard Relay mode. "
            "Tier 3: all core practicum tools work 100% offline."
        )

    return {
        "name": "browser",
        "required": False,
        "status": status,
        "summary": summary,
        "details": {
            "binary_found": bool(browser_bin),
            "binary": redact_home(browser_bin),
            "state_file": redact_home(state_file),
            "state_file_exists": state_exists,
            "cdp_status": cdp_status,
            "cdp_port": port,
            "cdp_product": cdp_product,
            "open_pages": open_pages,
        },
        "hint": hint,
    }


def check_chaoxing_cookies() -> dict[str, Any]:
    state_dir = Path.home() / ".nwafu-db-practicum"
    cookies_path = Path(
        os.environ.get("CHAOXING_COOKIES_FILE", str(state_dir / "chaoxing-cookies.json"))
    )
    if not cookies_path.is_file():
        return {
            "name": "chaoxing_cookies",
            "required": False,
            "status": "info",
            "summary": "Not synced yet (expected before first Chaoxing CLI query)",
            "details": {
                "path": redact_home(cookies_path),
                "exists": False,
            },
            "hint": "After logging in via the managed browser, run: python3 scripts/chaoxing/cli.py sync-cookies",
        }

    st = cookies_path.stat()
    age_seconds = max(0.0, datetime.datetime.now(datetime.timezone.utc).timestamp() - st.st_mtime)
    age_hours = round(age_seconds / 3600.0, 2)
    mode_octal = None
    perm_warning = False
    if os.name != "nt":
        mode_bits = stat.S_IMODE(st.st_mode)
        mode_octal = oct(mode_bits)
        perm_warning = bool(mode_bits & 0o077)

    # Count entries without exposing cookie names, values, or domains.
    entry_count = None
    valid_json = False
    try:
        parsed = json.loads(cookies_path.read_text(encoding="utf-8"))
        valid_json = True
        if isinstance(parsed, list):
            entry_count = len(parsed)
        elif isinstance(parsed, dict):
            if isinstance(parsed.get("cookies"), list):
                entry_count = len(parsed["cookies"])
            else:
                entry_count = len(parsed)
    except Exception:
        valid_json = False

    if not valid_json:
        status = "warn"
        summary = f"Cookie file exists ({st.st_size} B, age {_format_age(age_seconds)}) but JSON is unreadable"
        hint = "Re-sync cookies: python3 scripts/chaoxing/cli.py sync-cookies"
    elif perm_warning:
        status = "warn"
        summary = (
            f"Present ({entry_count} entries, age {_format_age(age_seconds)}), "
            f"but permissions are {mode_octal} (recommend 0o600)"
        )
        hint = f"Restrict permissions: chmod 600 \"{redact_home(cookies_path)}\""
    else:
        status = "ok"
        perm_note = f", mode {mode_octal}" if mode_octal else ""
        count_note = f"{entry_count} entries, " if entry_count is not None else ""
        summary = f"Present ({count_note}age {_format_age(age_seconds)}{perm_note}; values redacted)"
        hint = None
        if age_hours > 24 * 7:
            hint = "Cookie file is over 7 days old; run sync-cookies or re-login if Chaoxing CLI reports expired."

    return {
        "name": "chaoxing_cookies",
        "required": False,
        "status": status,
        "summary": summary,
        "details": {
            "path": redact_home(cookies_path),
            "exists": True,
            "size_bytes": st.st_size,
            "age_hours": age_hours,
            "valid_json": valid_json,
            "entry_count": entry_count,
            "permissions": mode_octal,
            "permissions_too_open": perm_warning,
        },
        "hint": hint,
    }


def check_typst() -> dict[str, Any]:
    typst_bin = shutil.which("typst")
    if not typst_bin:
        return {
            "name": "typst",
            "required": False,
            "status": "warn",
            "summary": "Typst CLI not found in PATH (optional; core Python checks unaffected)",
            "details": {
                "installed": False,
                "version": None,
                "cjk_fonts_found": [],
                "matched_presets": [],
            },
            "hint": "Optional for PDF report compilation. Install Typst (macOS: brew install typst; Windows: winget install Typst.Typst; Linux: cargo/release binary).",
        }

    version = None
    try:
        res = subprocess.run(
            [typst_bin, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        if res.returncode == 0:
            version = res.stdout.strip().splitlines()[0]
    except Exception:
        pass

    fonts_lower: dict[str, str] = {}
    try:
        res = subprocess.run(
            [typst_bin, "fonts"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                name = line.strip()
                if name:
                    fonts_lower[name.lower()] = name
    except Exception:
        pass

    matched_presets = [
        preset
        for preset, font_names in TYPST_FONT_PRESETS.items()
        if any(fn.lower() in fonts_lower for fn in font_names)
    ]
    cjk_fonts = sorted(
        {
            orig
            for lower, orig in fonts_lower.items()
            if any(kw in lower for kw in CJK_FONT_KEYWORDS)
        }
    )

    if cjk_fonts:
        status = "ok"
        presets_str = ", ".join(matched_presets) if matched_presets else "custom"
        summary = f"{version or 'typst'}; {len(cjk_fonts)} CJK font(s) matched (presets: {presets_str})"
        hint = None
    else:
        status = "warn"
        summary = f"{version or 'typst'}; no common CJK fonts detected"
        hint = "Install Noto Serif/Sans CJK SC or Source Han Serif/Sans SC for Chinese PDF compilation."

    return {
        "name": "typst",
        "required": False,
        "status": status,
        "summary": summary,
        "details": {
            "installed": True,
            "binary": redact_home(typst_bin),
            "version": version,
            "cjk_fonts_found": cjk_fonts[:20],
            "cjk_font_count": len(cjk_fonts),
            "matched_presets": matched_presets,
        },
        "hint": hint,
    }


def check_libreoffice() -> dict[str, Any]:
    soffice_bin = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice_bin:
        for cand in (
            Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"),
            Path("/usr/bin/soffice"),
            Path(r"C:\Program Files\LibreOffice\program\soffice.exe"),
        ):
            if cand.is_file():
                soffice_bin = str(cand)
                break
    if not soffice_bin:
        return {
            "name": "libreoffice",
            "required": False,
            "status": "info",
            "summary": "Optional LibreOffice not found (only needed for PPTX->PDF/PNG preview; core Python checks unaffected)",
            "details": {"installed": False, "binary": None},
            "hint": "Install LibreOffice only if you need scripts/ppt/render_pptx_preview.py.",
        }
    return {
        "name": "libreoffice",
        "required": False,
        "status": "ok",
        "summary": f"LibreOffice available ({redact_home(soffice_bin)})",
        "details": {"installed": True, "binary": redact_home(soffice_bin)},
        "hint": None,
    }


def check_python_pptx() -> dict[str, Any]:
    spec = importlib.util.find_spec("pptx")
    if spec is None:
        return {
            "name": "python_pptx",
            "required": False,
            "status": "info",
            "summary": "Optional package python-pptx not installed (built-in scripts/ppt/build_pptx.py needs zero deps)",
            "details": {"installed": False, "version": None},
            "hint": "Default .pptx builder uses pure stdlib; install python-pptx in a project venv only for custom scripts.",
        }

    version = None
    try:
        version = importlib.metadata.version("python-pptx")
    except Exception:
        pass

    return {
        "name": "python_pptx",
        "required": False,
        "status": "ok",
        "summary": f"python-pptx installed ({version or 'version unknown'})",
        "details": {"installed": True, "version": version},
        "hint": None,
    }


def check_installations(repo_root: Path) -> dict[str, Any]:
    home = Path.home()
    resolved_repo = repo_root.resolve()
    entries: list[dict[str, Any]] = []
    linked_here = 0
    copied_here = 0
    issues = 0

    for harness, rel in HARNESS_REL_PATHS:
        target = home / rel
        if target.is_symlink():
            try:
                raw_link = os.readlink(target)
                link_resolved = target.resolve(strict=False)
                if not target.exists():
                    state = "broken_symlink"
                    issues += 1
                elif link_resolved == resolved_repo:
                    state = "linked_this_repo"
                    linked_here += 1
                else:
                    state = "linked_other"
                entries.append(
                    {
                        "harness": harness,
                        "path": redact_home(target),
                        "state": state,
                        "link_target": redact_home(link_resolved if target.exists() else raw_link),
                    }
                )
            except OSError:
                issues += 1
                entries.append(
                    {
                        "harness": harness,
                        "path": redact_home(target),
                        "state": "unreadable_symlink",
                    }
                )
        elif target.is_dir():
            has_skill_md = (target / "SKILL.md").is_file()
            state = "copy_dir" if has_skill_md else "foreign_dir"
            if has_skill_md:
                copied_here += 1
            else:
                issues += 1
            entries.append(
                {
                    "harness": harness,
                    "path": redact_home(target),
                    "state": state,
                }
            )
        elif target.exists():
            issues += 1
            entries.append(
                {
                    "harness": harness,
                    "path": redact_home(target),
                    "state": "file_conflict",
                }
            )
        else:
            entries.append(
                {
                    "harness": harness,
                    "path": redact_home(target),
                    "state": "absent",
                }
            )

    installed_total = linked_here + copied_here
    if issues > 0:
        status = "warn"
        summary = f"{installed_total} installed, {issues} location(s) need attention"
        hint = "Inspect flagged paths or reinstall via scripts/install.sh (macOS/Linux) or scripts/install.ps1 (Windows)."
    elif installed_total > 0:
        active = [
            f"{e['harness']} ({'link' if e['state'] == 'linked_this_repo' else 'copy'})"
            for e in entries
            if e["state"] in {"linked_this_repo", "copy_dir"}
        ]
        status = "ok"
        summary = f"Installed in: {', '.join(active)}"
        hint = None
    else:
        status = "info"
        summary = "Not yet linked into any harness skill directory"
        hint = (
            "Install with: ./scripts/install.sh (macOS/Linux) "
            "or .\\scripts\\install.ps1 (Windows PowerShell)"
        )

    return {
        "name": "installations",
        "required": False,
        "status": status,
        "summary": summary,
        "details": {"targets": entries},
        "hint": hint,
    }


def check_course_config(repo_root: Path) -> dict[str, Any]:
    cfg_path = repo_root / "config" / "course.yaml"
    if not cfg_path.is_file():
        return {
            "name": "course_config",
            "required": True,
            "status": "fail",
            "summary": "Missing config/course.yaml",
            "details": {"path": "config/course.yaml", "exists": False},
            "hint": "Restore config/course.yaml (single source of truth for course parameters and weights).",
        }

    try:
        cfg = load_course_config(cfg_path)
    except (OSError, ValueError) as exc:
        return {
            "name": "course_config",
            "required": True,
            "status": "fail",
            "summary": f"Invalid config/course.yaml: {exc}",
            "details": {"path": "config/course.yaml", "exists": True, "error": str(exc)},
            "hint": "Fix YAML syntax or parameter ranges in config/course.yaml.",
        }

    required_sections = ("course", "database", "requirements", "assessment", "authority_order")
    missing_sections = [s for s in required_sections if s not in cfg.raw]

    weight_keys = ("report_and_implementation", "presentation", "chaoxing", "attendance")
    weights = {k: cfg.assessment_weights[k] for k in weight_keys if k in cfg.assessment_weights}
    weight_sum = sum(weights.values()) if len(weights) == len(weight_keys) else None

    if missing_sections:
        status = "fail"
        summary = f"config/course.yaml missing section(s): {', '.join(missing_sections)}"
        hint = "Ensure config/course.yaml defines course, database, requirements, assessment, and authority_order."
    elif weight_sum != 100:
        status = "fail"
        summary = f"config/course.yaml assessment weights invalid (sum={weight_sum}, expected 100)"
        hint = "Check assessment.weights in config/course.yaml so report+presentation+chaoxing+attendance = 100."
    else:
        status = "ok"
        summary = (
            f"config/course.yaml valid "
            f"(rows={cfg.rows_min}..{cfg.rows_max}, dfd={cfg.dfd_levels}, "
            f"nf={cfg.normal_form}, defense={cfg.defense_minutes}m, weights sum=100: {weights})"
        )
        hint = None

    return {
        "name": "course_config",
        "required": True,
        "status": status,
        "summary": summary,
        "details": {
            "path": "config/course.yaml",
            "exists": True,
            "missing_sections": missing_sections,
            "rows_per_table": {"min": cfg.rows_min, "max": cfg.rows_max},
            "dfd_levels": cfg.dfd_levels,
            "normal_form": cfg.normal_form,
            "defense_minutes": cfg.defense_minutes,
            "weights": weights,
            "weight_sum": weight_sum,
        },
        "hint": hint,
    }


def check_schemas(repo_root: Path) -> dict[str, Any]:
    schemas_dir = repo_root / "schemas"
    if not schemas_dir.is_dir():
        return {
            "name": "schemas",
            "required": True,
            "status": "fail",
            "summary": "Missing schemas/ directory (0/9 schema files)",
            "details": {
                "path": "schemas/",
                "exists": False,
                "expected": len(EXPECTED_SCHEMAS),
                "missing": list(EXPECTED_SCHEMAS),
                "invalid": [],
            },
            "hint": "Ensure all 9 JSON Schema files exist under schemas/.",
        }

    missing: list[str] = []
    invalid: list[str] = []
    valid_count = 0
    for name in EXPECTED_SCHEMAS:
        p = schemas_dir / name
        if not p.is_file():
            missing.append(name)
            continue
        try:
            parsed = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(parsed, dict):
                invalid.append(f"{name}: top-level must be object")
            else:
                valid_count += 1
        except (OSError, json.JSONDecodeError) as exc:
            invalid.append(f"{name}: {exc}")

    ok = not missing and not invalid
    if ok:
        summary = f"JSON Schemas complete & valid ({valid_count}/{len(EXPECTED_SCHEMAS)})"
        hint = None
    else:
        parts = []
        if missing:
            parts.append(f"missing {len(missing)}: {', '.join(missing[:4])}" + ("..." if len(missing) > 4 else ""))
        if invalid:
            parts.append(f"invalid {len(invalid)}: {invalid[0]}")
        summary = f"JSON Schemas incomplete ({valid_count}/{len(EXPECTED_SCHEMAS)}; {'; '.join(parts)})"
        hint = "Restore or fix missing/invalid *.schema.json files under schemas/."

    return {
        "name": "schemas",
        "required": True,
        "status": "ok" if ok else "fail",
        "summary": summary,
        "details": {
            "path": "schemas/",
            "exists": True,
            "expected": len(EXPECTED_SCHEMAS),
            "valid_count": valid_count,
            "missing": missing,
            "invalid": invalid,
        },
        "hint": hint,
    }


def run_checks(repo_root: Path, skip_network: bool = False) -> dict[str, Any]:
    checks = [
        check_python(),
        check_repo(repo_root),
        check_course_config(repo_root),
        check_schemas(repo_root),
        check_browser(skip_network=skip_network),
        check_chaoxing_cookies(),
        check_typst(),
        check_libreoffice(),
        check_python_pptx(),
        check_installations(repo_root),
    ]
    core_ready = all(c["status"] == "ok" for c in checks if c["required"])
    optional_checks = [c for c in checks if not c["required"]]
    optional_warnings = sum(1 for c in optional_checks if c["status"] == "warn")
    optional_missing_tools = [
        c["name"] for c in optional_checks if c["name"] in {"typst", "browser"} and c["status"] != "ok"
    ]
    optional_ready = optional_warnings == 0 and not optional_missing_tools
    warnings = sum(1 for c in checks if c["status"] == "warn")
    failures = sum(1 for c in checks if c["status"] == "fail")
    return {
        "skill": SKILL_NAME,
        "core_ready": core_ready,
        "optional_ready": optional_ready,
        "optional_missing_tools": optional_missing_tools,
        "failures": failures,
        "warnings": warnings,
        "checked_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "checks": checks,
    }


def render_text(report: dict[str, Any]) -> str:
    tag_map = {"ok": "[OK]  ", "warn": "[WARN]", "info": "[INFO]", "fail": "[FAIL]"}
    lines = [
        f"{report['skill']} doctor",
        "-" * 60,
    ]
    for group_title, is_req in (("Required (core runtime & specs):", True), ("Optional (PDF / browser / Chaoxing / integrations):", False)):
        lines.append(group_title)
        for c in report["checks"]:
            if bool(c.get("required")) != is_req:
                continue
            tag = tag_map.get(c["status"], "[INFO]")
            role = "[REQ]" if is_req else "[OPT]"
            lines.append(f"  {tag} {role} {c['name']:<17} {c['summary']}")
            if c["name"] == "installations":
                for t in c["details"]["targets"]:
                    if t["state"] != "absent":
                        extra = f" -> {t['link_target']}" if t.get("link_target") else ""
                        lines.append(f"               - {t['harness']}: {t['state']} ({t['path']}{extra})")
            if c.get("hint"):
                lines.append(f"               hint: {c['hint']}")
    lines.append("-" * 60)
    if not report["core_ready"]:
        verdict = "NOT READY (required check failed)"
    elif report.get("optional_ready"):
        verdict = "READY (all required & optional tools OK)"
    else:
        missing = ", ".join(report.get("optional_missing_tools") or []) or "see warnings"
        verdict = f"PARTIAL (core ready; optional unavailable/warn: {missing})"
    lines.append(
        f"Result: {verdict} | failures={report['failures']}, warnings={report['warnings']}"
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = argparse.ArgumentParser(
        description="Non-destructive readiness check for nwafu-db-practicum."
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Override repository root directory (default: auto-detected).",
    )
    parser.add_argument(
        "--no-network",
        action="store_true",
        help="Skip localhost CDP HTTP probe.",
    )
    args = parser.parse_args(argv)

    repo_root = args.repo_root.expanduser().resolve()
    report = run_checks(repo_root, skip_network=args.no_network)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render_text(report))

    return 0 if report["core_ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
