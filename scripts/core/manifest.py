"""Strict manifest loading, SHA-256 hashing, and atomic persistence."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .status import Status
from .workspace import normalize_rel_path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_SCHEMA_PATH = REPO_ROOT / "schemas" / "build-manifest.schema.json"
_JSON_SCHEMA_MODULE_PATH = REPO_ROOT / "scripts" / "qa" / "json_schema.py"

_SCHEMA_MOD_CACHE: Any = None


def _load_json_schema_module() -> Any:
    """Load ``scripts/qa/json_schema.py`` without mutating global ``sys.path``."""
    global _SCHEMA_MOD_CACHE
    if _SCHEMA_MOD_CACHE is not None:
        return _SCHEMA_MOD_CACHE
    spec = importlib.util.spec_from_file_location("_nwafu_qa_json_schema", _JSON_SCHEMA_MODULE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load schema validator module: {_JSON_SCHEMA_MODULE_PATH}")
    mod = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    _SCHEMA_MOD_CACHE = mod
    return mod


def sha256_file(path: str | Path, *, chunk_size: int = 65536) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of a file."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


@dataclass
class ManifestLoadResult:
    """Outcome of strict manifest loading + schema validation."""

    status: Status  # Status.PASS | Status.MISSING | Status.CORRUPT
    path: Path
    data: dict[str, Any] | None = None
    errors: list[str] = field(default_factory=list)
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.status is Status.PASS

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "path": str(self.path),
            "reason": self.reason,
            "errors": list(self.errors),
        }


def validate_manifest_data(
    data: Any,
    *,
    schema_path: str | Path | None = None,
    strict_unknown: bool = True,
) -> list[str]:
    """Validate parsed manifest JSON against ``build-manifest.schema.json``."""
    if not isinstance(data, dict):
        return [f"$: Manifest root must be a JSON object, got {type(data).__name__}"]
    schema_mod = _load_json_schema_module()
    target_schema = Path(schema_path).expanduser().resolve() if schema_path else DEFAULT_SCHEMA_PATH
    diags = schema_mod.validate_against_schema(
        data,
        target_schema,
        strict_unknown=strict_unknown,
    )
    errors: list[str] = []
    for d in diags:
        if getattr(d, "severity", "error") == "error":
            errors.append(f"{d.path}: {d.message}")
    return errors


def load_manifest_strict(
    path: str | Path,
    *,
    schema_path: str | Path | None = None,
    strict_unknown: bool = True,
) -> ManifestLoadResult:
    """Strictly load and schema-validate a build/SQL manifest.

    Returns:
    - ``Status.MISSING`` if the manifest file does not exist.
    - ``Status.CORRUPT`` if the path is not a regular file, UTF-8/JSON decoding fails,
      the file is empty, or schema validation reports any error.
    - ``Status.PASS`` with ``data`` populated if valid.
    """
    p = Path(path).expanduser()
    if not p.exists():
        msg = f"Manifest not found: {p}"
        return ManifestLoadResult(status=Status.MISSING, path=p, errors=[msg], reason=msg)
    if not p.is_file():
        msg = f"Manifest path is not a regular file: {p}"
        return ManifestLoadResult(status=Status.CORRUPT, path=p, errors=[msg], reason=msg)

    try:
        raw_bytes = p.read_bytes()
    except OSError as exc:
        msg = f"Unable to read manifest '{p.name}': {exc}"
        return ManifestLoadResult(status=Status.CORRUPT, path=p, errors=[msg], reason=msg)

    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        lineno = raw_bytes[: exc.start].count(b"\n") + 1
        last_nl = raw_bytes[: exc.start].rfind(b"\n")
        colno = exc.start - last_nl
        msg = f"Invalid UTF-8 in manifest '{p.name}:{lineno}:{colno}': {exc.reason}"
        return ManifestLoadResult(status=Status.CORRUPT, path=p, errors=[msg], reason=msg)

    if not text.strip():
        msg = f"Empty manifest file: {p.name}"
        return ManifestLoadResult(status=Status.CORRUPT, path=p, errors=[msg], reason=msg)

    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        msg = f"Invalid JSON in manifest '{p.name}:{exc.lineno}:{exc.colno}': {exc.msg}"
        return ManifestLoadResult(status=Status.CORRUPT, path=p, errors=[msg], reason=msg)

    errors = validate_manifest_data(data, schema_path=schema_path, strict_unknown=strict_unknown)
    if errors:
        reason = f"Schema validation failed for '{p.name}': {errors[0]}"
        return ManifestLoadResult(status=Status.CORRUPT, path=p, data=None, errors=errors, reason=reason)

    return ManifestLoadResult(status=Status.PASS, path=p, data=data)


def save_manifest_atomic(
    path: str | Path,
    data: Mapping[str, Any],
    *,
    validate: bool = False,
    schema_path: str | Path | None = None,
) -> Path:
    """Atomically write manifest JSON via temp file + ``os.fsync`` + ``os.replace``."""
    target = Path(path).expanduser()
    payload = dict(data)
    if validate:
        errors = validate_manifest_data(payload, schema_path=schema_path)
        if errors:
            raise ValueError(f"Refusing to save invalid manifest '{target.name}': {'; '.join(errors)}")

    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(serialized)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target


def build_artifact_entry(
    ws_root: str | Path,
    rel_path: str | Path,
    *,
    stage: str = "",
    encoding: str = "utf-8",
    producer: str | None = None,
    inputs: Iterable[str | Path] | None = None,
    origin: str = "generated",
    required: bool | None = None,
) -> dict[str, Any]:
    """Construct a manifest artifact record with SHA-256, size, and input provenance."""
    root = Path(ws_root).expanduser().resolve()
    rel = normalize_rel_path(rel_path)
    fp = (root / rel).resolve()
    entry: dict[str, Any] = {
        "path": rel,
        "sha256": sha256_file(fp),
        "size": fp.stat().st_size,
        "origin": origin,
    }
    if stage:
        entry["stage"] = stage
    if encoding:
        entry["encoding"] = encoding
    if producer:
        entry["producer"] = producer
    if inputs is not None:
        norm_inputs: list[str] = []
        input_hashes: dict[str, str] = {}
        for item in inputs:
            inp_rel = normalize_rel_path(item)
            norm_inputs.append(inp_rel)
            inp_fp = root / inp_rel
            if inp_fp.is_file():
                input_hashes[inp_rel] = sha256_file(inp_fp)
        entry["inputs"] = norm_inputs
        if input_hashes:
            entry["input_hashes"] = input_hashes
    if required is not None:
        entry["required"] = required
    return entry
