"""Zero-dependency single-source-of-truth loader for ``config/course.yaml``."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .io_utils import read_text_utf8

ENV_COURSE_CONFIG = "NWAFU_COURSE_CONFIG"
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent.parent / "config" / "course.yaml"

_INT_RE = re.compile(r"^[+-]?[0-9]+$")
_FLOAT_RE = re.compile(r"^[+-]?(?:[0-9]+\.[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$|^[+-]?[0-9]+[eE][+-]?[0-9]+$")


@dataclass(frozen=True)
class CourseConfig:
    """Typed course configuration parsed from ``config/course.yaml``."""

    rows_min: int
    rows_max: int
    dfd_levels: int
    normal_form: str
    defense_minutes: int | float
    required_objects: tuple[str, ...]
    assessment_weights: dict[str, int | float]
    db_vendor: str
    db_version: str
    client: str
    raw: dict[str, Any]
    source_path: Path | None = None


def _strip_comment(line: str) -> str:
    """Remove trailing ``#`` comment outside single/double quotes."""
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(line):
        if in_double:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_double = False
        elif in_single:
            if ch == "'":
                in_single = False
        else:
            if ch == '"':
                in_double = True
            elif ch == "'":
                in_single = True
            elif ch == "#":
                # In YAML, inline comments require leading whitespace or start-of-line.
                if idx == 0 or line[idx - 1] in (" ", "\t"):
                    return line[:idx].rstrip()
    return line.rstrip()


def _find_key_value_sep(content: str) -> int:
    """Return index of the mapping colon ``:`` outside quotes and flow brackets, or -1."""
    in_single = False
    in_double = False
    escaped = False
    depth = 0
    for idx, ch in enumerate(content):
        if in_double:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_double = False
        elif in_single:
            if ch == "'":
                in_single = False
        else:
            if ch == '"':
                in_double = True
            elif ch == "'":
                in_single = True
            elif ch in ("[", "{"):
                depth += 1
            elif ch in ("]", "}"):
                depth = max(0, depth - 1)
            elif ch == ":" and depth == 0:
                if idx + 1 == len(content) or content[idx + 1] in (" ", "\t"):
                    return idx
    return -1


def _split_flow_items(inner: str) -> list[str]:
    """Split a flow sequence/mapping body on top-level commas."""
    items: list[str] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    escaped = False
    depth = 0
    for ch in inner:
        if in_double:
            buf.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_double = False
        elif in_single:
            buf.append(ch)
            if ch == "'":
                in_single = False
        else:
            if ch == '"':
                in_double = True
                buf.append(ch)
            elif ch == "'":
                in_single = True
                buf.append(ch)
            elif ch in ("[", "{"):
                depth += 1
                buf.append(ch)
            elif ch in ("]", "}"):
                depth = max(0, depth - 1)
                buf.append(ch)
            elif ch == "," and depth == 0:
                token = "".join(buf).strip()
                if token:
                    items.append(token)
                buf = []
            else:
                buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        items.append(tail)
    return items


def _unquote_double(token: str, lineno: int) -> str:
    body = token[1:-1]
    out: list[str] = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            mapping = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\", "/": "/"}
            if nxt in mapping:
                out.append(mapping[nxt])
                i += 2
                continue
            if nxt == "u" and i + 6 <= len(body):
                hex_part = body[i + 2 : i + 6]
                try:
                    out.append(chr(int(hex_part, 16)))
                    i += 6
                    continue
                except ValueError as exc:
                    raise ValueError(f"YAML parse error at line {lineno}: invalid unicode escape") from exc
        out.append(ch)
        i += 1
    return "".join(out)


def _parse_scalar(token: str, lineno: int) -> Any:
    s = token.strip()
    if s == "":
        return ""
    if s.startswith('"'):
        if len(s) < 2 or not s.endswith('"'):
            raise ValueError(f"YAML parse error at line {lineno}: unterminated double-quoted string")
        return _unquote_double(s, lineno)
    if s.startswith("'"):
        if len(s) < 2 or not s.endswith("'"):
            raise ValueError(f"YAML parse error at line {lineno}: unterminated single-quoted string")
        return s[1:-1].replace("''", "'")
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(item, lineno) for item in _split_flow_items(inner)]
    if s.startswith("{") and s.endswith("}"):
        inner = s[1:-1].strip()
        if not inner:
            return {}
        result: dict[str, Any] = {}
        for item in _split_flow_items(inner):
            sep = _find_key_value_sep(item)
            if sep < 0:
                raise ValueError(f"YAML parse error at line {lineno}: invalid flow mapping entry {item!r}")
            k = str(_parse_scalar(item[:sep], lineno))
            v = _parse_scalar(item[sep + 1 :], lineno)
            result[k] = v
        return result

    lower = s.lower()
    if lower in ("null", "~", "none"):
        return None
    if lower == "true":
        return True
    if lower == "false":
        return False
    if _INT_RE.match(s):
        return int(s)
    if _FLOAT_RE.match(s):
        return float(s)
    return s


def _preprocess_lines(text: str) -> list[tuple[int, int, str]]:
    """Return list of (lineno, indent, stripped_content) skipping blanks and comments."""
    cleaned = text.lstrip("\ufeff")
    items: list[tuple[int, int, str]] = []
    for lineno, raw_line in enumerate(cleaned.splitlines(), start=1):
        without_comment = _strip_comment(raw_line)
        if not without_comment.strip():
            continue
        indent = len(without_comment) - len(without_comment.lstrip(" "))
        if "\t" in without_comment[: indent + 1]:
            # Check leading indentation for tabs only.
            leading = without_comment[: len(without_comment) - len(without_comment.lstrip(" \t"))]
            if "\t" in leading:
                raise ValueError(f"YAML parse error at line {lineno}: tabs are not allowed for indentation")
        items.append((lineno, indent, without_comment.lstrip(" ")))
    return items


class _YamlParser:
    def __init__(self, lines: list[tuple[int, int, str]]) -> None:
        self.lines = lines
        self.pos = 0

    def parse(self) -> Any:
        if not self.lines:
            return {}
        return self._parse_block(self.lines[0][1])

    def _is_list_marker(self, content: str) -> bool:
        return content == "-" or content.startswith("- ")

    def _parse_block(self, expected_indent: int) -> Any:
        lineno, indent, content = self.lines[self.pos]
        if indent < expected_indent:
            return None
        if indent > expected_indent:
            raise ValueError(f"YAML parse error at line {lineno}: unexpected indentation")
        if self._is_list_marker(content):
            return self._parse_list(expected_indent)
        return self._parse_mapping(expected_indent)

    def _parse_mapping(self, base_indent: int) -> dict[str, Any]:
        result: dict[str, Any] = {}
        while self.pos < len(self.lines):
            lineno, indent, content = self.lines[self.pos]
            if indent < base_indent:
                break
            if indent > base_indent:
                raise ValueError(f"YAML parse error at line {lineno}: unexpected indentation in mapping")
            if self._is_list_marker(content):
                break
            sep = _find_key_value_sep(content)
            if sep < 0:
                raise ValueError(f"YAML parse error at line {lineno}: expected 'key: value', got {content!r}")
            raw_key = content[:sep].strip()
            key = str(_parse_scalar(raw_key, lineno)) if raw_key[:1] in ("'", '"') else raw_key
            rest = content[sep + 1 :].strip()
            self.pos += 1
            if rest:
                result[key] = _parse_scalar(rest, lineno)
            else:
                if self.pos < len(self.lines) and self.lines[self.pos][1] > base_indent:
                    result[key] = self._parse_block(self.lines[self.pos][1])
                elif (
                    self.pos < len(self.lines)
                    and self.lines[self.pos][1] == base_indent
                    and self._is_list_marker(self.lines[self.pos][2])
                ):
                    result[key] = self._parse_list(base_indent)
                else:
                    result[key] = None
        return result

    def _parse_list(self, base_indent: int) -> list[Any]:
        items: list[Any] = []
        while self.pos < len(self.lines):
            lineno, indent, content = self.lines[self.pos]
            if indent < base_indent:
                break
            if indent > base_indent:
                raise ValueError(f"YAML parse error at line {lineno}: unexpected indentation in list")
            if not self._is_list_marker(content):
                break
            rest = content[1:].strip() if content != "-" else ""
            self.pos += 1
            if not rest:
                if self.pos < len(self.lines) and self.lines[self.pos][1] > base_indent:
                    items.append(self._parse_block(self.lines[self.pos][1]))
                else:
                    items.append(None)
                continue

            sep = _find_key_value_sep(rest)
            if sep >= 0:
                # Inline dict starting on the '-' line, e.g. `- name: foo`.
                item_dict: dict[str, Any] = {}
                raw_key = rest[:sep].strip()
                k = str(_parse_scalar(raw_key, lineno)) if raw_key[:1] in ("'", '"') else raw_key
                val_part = rest[sep + 1 :].strip()
                item_indent = base_indent + (len(content) - len(content[1:].lstrip(" ")))
                if val_part:
                    item_dict[k] = _parse_scalar(val_part, lineno)
                elif self.pos < len(self.lines) and self.lines[self.pos][1] > item_indent:
                    item_dict[k] = self._parse_block(self.lines[self.pos][1])
                else:
                    item_dict[k] = None
                if self.pos < len(self.lines) and self.lines[self.pos][1] == item_indent and not self._is_list_marker(self.lines[self.pos][2]):
                    extra = self._parse_mapping(item_indent)
                    item_dict.update(extra)
                items.append(item_dict)
            else:
                items.append(_parse_scalar(rest, lineno))
        return items


def parse_course_yaml(text: str) -> dict[str, Any]:
    """Parse a YAML subset document into a Python dictionary using stdlib only."""
    lines = _preprocess_lines(text)
    parsed = _YamlParser(lines).parse()
    if not isinstance(parsed, dict):
        raise ValueError("Course YAML root must be a mapping")
    return parsed


def resolve_course_config_path(config_path: str | Path | None = None) -> Path:
    """Resolve the active ``course.yaml`` path.

    Priority: explicit ``config_path`` argument > ``NWAFU_COURSE_CONFIG`` env var > repo default.
    """
    if config_path is not None:
        return Path(config_path).expanduser().resolve()
    env_val = os.environ.get(ENV_COURSE_CONFIG, "").strip()
    if env_val:
        return Path(env_val).expanduser().resolve()
    return DEFAULT_CONFIG_PATH.resolve()


def _split_engine(engine: str) -> tuple[str, str]:
    text = engine.strip()
    if not text:
        return ("", "")
    parts = text.split(None, 1)
    if len(parts) == 1:
        return (parts[0], "")
    return (parts[0], parts[1].strip())


def _require_mapping(raw: dict[str, Any], key: str) -> dict[str, Any]:
    val = raw.get(key)
    if val is None:
        return {}
    if not isinstance(val, dict):
        raise ValueError(f"Expected mapping for '{key}' in course config")
    return val


def load_course_config(config_path: str | Path | None = None) -> CourseConfig:
    """Load and validate ``config/course.yaml`` freshly on every call (never stale-cached)."""
    resolved_path = resolve_course_config_path(config_path)
    if not resolved_path.is_file():
        raise FileNotFoundError(f"Course config file not found: {resolved_path}")

    raw = parse_course_yaml(read_text_utf8(resolved_path, strip_bom=True))

    db_cfg = _require_mapping(raw, "database")
    req_cfg = _require_mapping(raw, "requirements")
    rows_cfg = _require_mapping(req_cfg, "rows_per_table")
    assess_cfg = _require_mapping(raw, "assessment")
    weights_raw = _require_mapping(assess_cfg, "weights")

    rows_min = rows_cfg.get("min", 10)
    rows_max = rows_cfg.get("max", 20)
    if isinstance(rows_min, bool) or not isinstance(rows_min, int):
        raise ValueError(f"Invalid requirements.rows_per_table.min: {rows_min!r}")
    if isinstance(rows_max, bool) or not isinstance(rows_max, int):
        raise ValueError(f"Invalid requirements.rows_per_table.max: {rows_max!r}")
    if rows_min < 0 or rows_max < rows_min:
        raise ValueError(f"Invalid rows_per_table range: min={rows_min}, max={rows_max}")

    dfd_levels = req_cfg.get("dfd_levels", 3)
    if isinstance(dfd_levels, bool) or not isinstance(dfd_levels, int) or dfd_levels < 1:
        raise ValueError(f"Invalid requirements.dfd_levels: {dfd_levels!r}")

    normal_form = str(req_cfg.get("normal_form", "3NF")).strip()
    if not normal_form:
        raise ValueError("requirements.normal_form must be non-empty")

    defense_minutes = req_cfg.get("defense_minutes", 5)
    if isinstance(defense_minutes, bool) or not isinstance(defense_minutes, (int, float)) or defense_minutes <= 0:
        raise ValueError(f"Invalid requirements.defense_minutes: {defense_minutes!r}")

    req_objs_raw = req_cfg.get("required_object_categories", [])
    if not isinstance(req_objs_raw, list):
        raise ValueError("requirements.required_object_categories must be a list")
    required_objects = tuple(str(item).strip() for item in req_objs_raw if str(item).strip())

    assessment_weights: dict[str, int | float] = {}
    for k, v in weights_raw.items():
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError(f"Invalid assessment.weights.{k}: {v!r}")
        assessment_weights[str(k)] = v

    engine_str = str(db_cfg.get("engine", "")).strip()
    derived_vendor, derived_version = _split_engine(engine_str)
    db_vendor = str(db_cfg.get("vendor", derived_vendor)).strip()
    db_version = str(db_cfg.get("version", derived_version)).strip()
    client = str(db_cfg.get("client", "")).strip()

    return CourseConfig(
        rows_min=rows_min,
        rows_max=rows_max,
        dfd_levels=dfd_levels,
        normal_form=normal_form,
        defense_minutes=defense_minutes,
        required_objects=required_objects,
        assessment_weights=assessment_weights,
        db_vendor=db_vendor,
        db_version=db_version,
        client=client,
        raw=raw,
        source_path=resolved_path,
    )
