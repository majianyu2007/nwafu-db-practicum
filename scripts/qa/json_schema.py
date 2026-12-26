"""Pure Python 3 stdlib JSON strict loader & Draft 2020-12 schema validator.

Provides:
  - load_json_strict(path): Strictly distinguishes MISSING / EMPTY / INVALID
    (with exact filename, line, column, and error message) / READY.
    Never swallows JSONDecodeError.
  - validate_against_schema(data, schema_name, ...): Validates a parsed JSON
    value against a formal schema in `<repo_root>/schemas/<schema_name>.schema.json`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMAS_DIR = Path(__file__).resolve().parent.parent.parent / "schemas"

SCHEMA_ALIASES: dict[str, str] = {
    "practicum": "practicum.schema.json",
    "tfd": "tfd.schema.json",
    "dfd": "dfd.schema.json",
    "er": "er.schema.json",
    "dd": "dd.schema.json",
    "relations": "relations.schema.json",
    "deck": "deck.schema.json",
    "project-facts": "project-facts.schema.json",
    "project_facts": "project-facts.schema.json",
    "build-manifest": "build-manifest.schema.json",
    "build_manifest": "build-manifest.schema.json",
    "sql-manifest": "build-manifest.schema.json",
    "sql_manifest": "build-manifest.schema.json",
}


@dataclass
class JsonLoadResult:
    status: str  # "READY" | "MISSING" | "EMPTY" | "INVALID"
    path: Path
    data: Any = None
    error: str = ""
    lineno: int | None = None
    colno: int | None = None

    def format_error(self) -> str:
        if self.status == "MISSING":
            return f"File not found: {self.path}"
        if self.status == "EMPTY":
            return f"Empty JSON file: {self.path}"
        if self.status == "INVALID":
            loc = ""
            if self.lineno is not None:
                loc = f":{self.lineno}"
                if self.colno is not None:
                    loc += f":{self.colno}"
            return f"Invalid JSON in {self.path.name}{loc}: {self.error}"
        return ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "status": self.status,
            "path": str(self.path),
        }
        if self.error:
            out["error"] = self.error
        if self.lineno is not None:
            out["lineno"] = self.lineno
        if self.colno is not None:
            out["colno"] = self.colno
        return out


@dataclass
class SchemaDiagnostic:
    severity: str  # "error" | "warning"
    code: str
    path: str      # JSON path e.g. "$.processes[0].id"
    message: str
    schema: str = ""

    def to_dict(self) -> dict[str, str]:
        d = {
            "severity": self.severity,
            "code": self.code,
            "path": self.path,
            "message": self.message,
        }
        if self.schema:
            d["schema"] = self.schema
        return d


def load_json_strict(path: str | Path) -> JsonLoadResult:
    """Strictly load a JSON file into one of four states: MISSING / EMPTY / INVALID / READY.

    Never swallows JSONDecodeError or UnicodeDecodeError; records exact filename,
    lineno, colno, and message for malformed JSON.
    """
    p = Path(path).expanduser()
    if not p.exists() or not p.is_file():
        return JsonLoadResult(status="MISSING", path=p, error=f"File not found: {p}")

    try:
        raw_bytes = p.read_bytes()
    except OSError as exc:
        return JsonLoadResult(status="INVALID", path=p, error=f"Unable to read file: {exc}")

    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        lineno = raw_bytes[: exc.start].count(b"\n") + 1
        last_nl = raw_bytes[: exc.start].rfind(b"\n")
        colno = exc.start - last_nl
        return JsonLoadResult(
            status="INVALID",
            path=p,
            error=f"Invalid UTF-8 byte sequence: {exc.reason}",
            lineno=lineno,
            colno=colno,
        )

    if not text.strip():
        return JsonLoadResult(status="EMPTY", path=p, error="File is empty or contains only whitespace")

    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return JsonLoadResult(
            status="INVALID",
            path=p,
            error=exc.msg,
            lineno=exc.lineno,
            colno=exc.colno,
        )

    return JsonLoadResult(status="READY", path=p, data=data)


def _resolve_schema_path(schema_name: str | Path, schemas_dir: Path | None = None) -> Path:
    base_dir = Path(schemas_dir) if schemas_dir else SCHEMAS_DIR
    s = str(schema_name).strip()
    cand = Path(s)
    if cand.is_file():
        return cand
    if s in SCHEMA_ALIASES:
        return base_dir / SCHEMA_ALIASES[s]
    if s.endswith(".schema.json"):
        return base_dir / s
    if s.endswith(".json"):
        return base_dir / s
    return base_dir / f"{s}.schema.json"


def load_schema(schema_name: str | Path, schemas_dir: Path | None = None) -> tuple[dict[str, Any], str]:
    """Load a formal schema JSON file by alias, filename, or path."""
    path = _resolve_schema_path(schema_name, schemas_dir)
    res = load_json_strict(path)
    if res.status != "READY" or not isinstance(res.data, dict):
        raise ValueError(res.format_error() or f"Schema {path} must be a JSON object")
    return res.data, path.name


def _matches_type(value: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return (isinstance(value, (int, float)) and not isinstance(value, bool))
    return True


def _resolve_pointer(root: dict[str, Any], ref: str) -> Any:
    if not ref.startswith("#/"):
        raise ValueError(f"Unsupported $ref '{ref}' (only local '#/' pointers are supported)")
    cur: Any = root
    for token in ref[2:].split("/"):
        token = token.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and token in cur:
            cur = cur[token]
        else:
            raise ValueError(f"Unresolvable $ref '{ref}'")
    return cur


def _json_type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _validate_node(
    value: Any,
    schema: dict[str, Any],
    root_schema: dict[str, Any],
    path: str,
    schema_label: str,
    strict_unknown: bool,
) -> list[SchemaDiagnostic]:
    diags: list[SchemaDiagnostic] = []

    if "$ref" in schema:
        target = _resolve_pointer(root_schema, str(schema["$ref"]))
        if isinstance(target, dict):
            diags.extend(
                _validate_node(value, target, root_schema, path, schema_label, strict_unknown)
            )
        return diags

    if "allOf" in schema and isinstance(schema["allOf"], list):
        for sub in schema["allOf"]:
            if isinstance(sub, dict):
                diags.extend(
                    _validate_node(value, sub, root_schema, path, schema_label, strict_unknown)
                )

    if "anyOf" in schema and isinstance(schema["anyOf"], list):
        branch_results = [
            _validate_node(value, sub, root_schema, path, schema_label, strict_unknown)
            for sub in schema["anyOf"]
            if isinstance(sub, dict)
        ]
        if not any(not any(d.severity == "error" for d in res) for res in branch_results):
            best = min(branch_results, key=lambda r: sum(1 for d in r if d.severity == "error")) if branch_results else []
            diags.append(
                SchemaDiagnostic(
                    "error",
                    "SCHEMA-ANYOF",
                    path,
                    f"Value does not match any allowed schema branch ({best[0].message if best else 'no matching branch'})",
                    schema_label,
                )
            )

    if "oneOf" in schema and isinstance(schema["oneOf"], list):
        branch_results = [
            _validate_node(value, sub, root_schema, path, schema_label, strict_unknown)
            for sub in schema["oneOf"]
            if isinstance(sub, dict)
        ]
        valid_branches = [i for i, res in enumerate(branch_results) if not any(d.severity == "error" for d in res)]
        if len(valid_branches) == 1:
            # Propagate warnings only from the unique matching branch
            diags.extend(d for d in branch_results[valid_branches[0]] if d.severity == "warning")
        elif len(valid_branches) == 0:
            # Pick the closest branch (fewest errors) to produce a helpful diagnostic
            if branch_results:
                def _branch_score(res: list[SchemaDiagnostic]) -> tuple[int, int]:
                    errs = [d for d in res if d.severity == "error"]
                    # Prefer branches that matched type / required keys over wrong-branch wrappers
                    return (len(errs), 0 if any(d.code != "SCHEMA-REQUIRED" for d in errs) else 1)

                # If input is an object with "pages", report errors from the bundle branch when present
                chosen = branch_results[-1] if (isinstance(value, dict) and "pages" in value and len(branch_results) > 1) else min(branch_results, key=_branch_score)
                err_msgs = [f"{d.path}: {d.message}" for d in chosen if d.severity == "error"][:4]
                diags.append(
                    SchemaDiagnostic(
                        "error",
                        "SCHEMA-ONEOF",
                        path,
                        f"Value failed schema match: {'; '.join(err_msgs)}",
                        schema_label,
                    )
                )
            else:
                diags.append(
                    SchemaDiagnostic("error", "SCHEMA-ONEOF", path, "No matching oneOf branch", schema_label)
                )
        else:
            # Note: some flexible schemas (e.g. colMeta) may technically allow overlap only when wrong,
            # so emit error strictly when multiple branches match.
            diags.append(
                SchemaDiagnostic(
                    "error",
                    "SCHEMA-ONEOF-AMBIGUOUS",
                    path,
                    f"Value matched {len(valid_branches)} branches of oneOf; expected exactly 1",
                    schema_label,
                )
            )

    if "type" in schema:
        expected_type = schema["type"]
        allowed = expected_type if isinstance(expected_type, list) else [expected_type]
        if not any(_matches_type(value, t) for t in allowed):
            diags.append(
                SchemaDiagnostic(
                    "error",
                    "SCHEMA-TYPE",
                    path,
                    f"Expected type {'|'.join(allowed)}, got {_json_type_name(value)}",
                    schema_label,
                )
            )
            return diags

    if "const" in schema:
        if value != schema["const"] or type(value) is not type(schema["const"]):
            diags.append(
                SchemaDiagnostic(
                    "error",
                    "SCHEMA-CONST",
                    path,
                    f"Expected constant value {schema['const']!r}, got {value!r}",
                    schema_label,
                )
            )

    if "enum" in schema and isinstance(schema["enum"], list):
        if not any(value == ev and (isinstance(value, bool) == isinstance(ev, bool)) for ev in schema["enum"]):
            diags.append(
                SchemaDiagnostic(
                    "error",
                    "SCHEMA-ENUM",
                    path,
                    f"Value {value!r} is not in allowed enum {schema['enum']!r}",
                    schema_label,
                )
            )

    if isinstance(value, str):
        if "minLength" in schema and len(value) < int(schema["minLength"]):
            diags.append(
                SchemaDiagnostic(
                    "error",
                    "SCHEMA-MINLENGTH",
                    path,
                    f"String length {len(value)} is shorter than minLength {schema['minLength']}",
                    schema_label,
                )
            )
        if "maxLength" in schema and len(value) > int(schema["maxLength"]):
            diags.append(
                SchemaDiagnostic(
                    "error",
                    "SCHEMA-MAXLENGTH",
                    path,
                    f"String length {len(value)} exceeds maxLength {schema['maxLength']}",
                    schema_label,
                )
            )
        if "pattern" in schema:
            pat = str(schema["pattern"])
            if re.search(pat, value) is None:
                diags.append(
                    SchemaDiagnostic(
                        "error",
                        "SCHEMA-PATTERN",
                        path,
                        f"String {value!r} does not match pattern {pat!r}",
                        schema_label,
                    )
                )

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            diags.append(
                SchemaDiagnostic(
                    "error",
                    "SCHEMA-MINIMUM",
                    path,
                    f"Value {value!r} is less than minimum {schema['minimum']!r}",
                    schema_label,
                )
            )
        if "maximum" in schema and value > schema["maximum"]:
            diags.append(
                SchemaDiagnostic(
                    "error",
                    "SCHEMA-MAXIMUM",
                    path,
                    f"Value {value!r} exceeds maximum {schema['maximum']!r}",
                    schema_label,
                )
            )

    if isinstance(value, list):
        if "minItems" in schema and len(value) < int(schema["minItems"]):
            diags.append(
                SchemaDiagnostic(
                    "error",
                    "SCHEMA-MINITEMS",
                    path,
                    f"Array has {len(value)} item(s); minimum required is {schema['minItems']}",
                    schema_label,
                )
            )
        if "maxItems" in schema and len(value) > int(schema["maxItems"]):
            diags.append(
                SchemaDiagnostic(
                    "error",
                    "SCHEMA-MAXITEMS",
                    path,
                    f"Array has {len(value)} item(s); maximum allowed is {schema['maxItems']}",
                    schema_label,
                )
            )
        if schema.get("uniqueItems"):
            seen: list[str] = []
            for idx, item in enumerate(value):
                key = json.dumps(item, sort_keys=True, ensure_ascii=False)
                if key in seen:
                    diags.append(
                        SchemaDiagnostic(
                            "error",
                            "SCHEMA-UNIQUEITEMS",
                            f"{path}[{idx}]",
                            f"Duplicate array item {item!r}",
                            schema_label,
                        )
                    )
                else:
                    seen.append(key)
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(value):
                diags.extend(
                    _validate_node(
                        item,
                        item_schema,
                        root_schema,
                        f"{path}[{idx}]",
                        schema_label,
                        strict_unknown,
                    )
                )

    if isinstance(value, dict):
        required = schema.get("required")
        if isinstance(required, list):
            for req_key in required:
                if req_key not in value:
                    diags.append(
                        SchemaDiagnostic(
                            "error",
                            "SCHEMA-REQUIRED",
                            f"{path}.{req_key}",
                            f"Missing required field '{req_key}'",
                            schema_label,
                        )
                    )
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        add_props = schema.get("additionalProperties", True)
        for key, prop_val in value.items():
            child_path = f"{path}.{key}"
            if key in props and isinstance(props[key], dict):
                diags.extend(
                    _validate_node(
                        prop_val,
                        props[key],
                        root_schema,
                        child_path,
                        schema_label,
                        strict_unknown,
                    )
                )
            elif add_props is False:
                sev = "error" if strict_unknown else "warning"
                diags.append(
                    SchemaDiagnostic(
                        sev,
                        "SCHEMA-UNKNOWN-FIELD",
                        child_path,
                        f"Unknown field '{key}' is not declared in schema '{schema_label}'",
                        schema_label,
                    )
                )
            elif isinstance(add_props, dict):
                diags.extend(
                    _validate_node(
                        prop_val,
                        add_props,
                        root_schema,
                        child_path,
                        schema_label,
                        strict_unknown,
                    )
                )

    return diags


def validate_against_schema(
    data: Any,
    schema_name: str | Path,
    *,
    strict_unknown: bool = False,
    schemas_dir: Path | None = None,
) -> list[SchemaDiagnostic]:
    """Validate parsed JSON data against a formal schema in `schemas/`.

    Returns a list of SchemaDiagnostic objects (empty list means valid with no warnings).
    """
    schema, label = load_schema(schema_name, schemas_dir=schemas_dir)
    return _validate_node(data, schema, schema, "$", label, strict_unknown)


def list_schemas(schemas_dir: Path | None = None) -> list[str]:
    """Return sorted schema filenames available in the schemas directory."""
    d = Path(schemas_dir) if schemas_dir else SCHEMAS_DIR
    if not d.is_dir():
        return []
    return sorted(p.name for p in d.glob("*.schema.json") if p.is_file())
