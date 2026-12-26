"""Strict manifest loading, SHA-256 hashing, and atomic persistence."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .status import Status
from .workspace import normalize_rel_path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_SCHEMA_PATH = REPO_ROOT / "schemas" / "build-manifest.schema.json"
STAGE_MANIFEST_FILENAME = ".practicum-stage-manifest.json"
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


def _atomic_write_json(target: Path, payload: Mapping[str, Any]) -> Path:
    """Atomically write JSON mapping via temp file + ``os.fsync`` + ``os.replace``."""
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(dict(payload), ensure_ascii=False, indent=2) + "\n"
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
    return _atomic_write_json(target, payload)


# ---------------------------------------------------------------------------
# Stage Artifact Manifest (two-layer ledger, independent of build_manifest.json)
# ---------------------------------------------------------------------------
def stage_manifest_path(ws_root: str | Path) -> Path:
    """Return canonical path to ``.practicum-stage-manifest.json`` inside ``ws_root``."""
    return Path(ws_root).expanduser().resolve() / STAGE_MANIFEST_FILENAME


def _validate_stage_map(stage_map: Any, root_prefix: str, errors: list[str]) -> None:
    if not isinstance(stage_map, dict):
        errors.append(f"{root_prefix}: expected JSON object, got {type(stage_map).__name__}")
        return

    for stage_name, stage_info in stage_map.items():
        if not isinstance(stage_name, str) or not stage_name.strip():
            errors.append(f"{root_prefix}: stage name must be a non-empty string, got {stage_name!r}")
            continue
        if not isinstance(stage_info, dict):
            errors.append(
                f"{root_prefix}.{stage_name}: expected JSON object, got {type(stage_info).__name__}"
            )
            continue
        artifacts = stage_info.get("artifacts")
        if not isinstance(artifacts, list):
            errors.append(
                f"{root_prefix}.{stage_name}.artifacts: expected list, got {type(artifacts).__name__}"
            )
            continue
        for idx, item in enumerate(artifacts):
            prefix = f"{root_prefix}.{stage_name}.artifacts[{idx}]"
            if not isinstance(item, dict):
                errors.append(f"{prefix}: expected JSON object, got {type(item).__name__}")
                continue
            item_path = item.get("path")
            if not isinstance(item_path, str) or not item_path.strip():
                errors.append(f"{prefix}.path: expected non-empty string")
            item_sha = item.get("sha256")
            if not isinstance(item_sha, str) or not item_sha.strip():
                errors.append(f"{prefix}.sha256: expected non-empty string")
            item_origin = item.get("origin")
            if not isinstance(item_origin, str) or not item_origin.strip():
                errors.append(f"{prefix}.origin: expected non-empty string")
            if "size" in item and (
                isinstance(item["size"], bool) or not isinstance(item["size"], int) or item["size"] < 0
            ):
                errors.append(f"{prefix}.size: expected non-negative integer")
            if "inputs" in item and (
                not isinstance(item["inputs"], list)
                or not all(isinstance(x, str) for x in item["inputs"])
            ):
                errors.append(f"{prefix}.inputs: expected list of strings")
            if "input_hashes" in item and (
                not isinstance(item["input_hashes"], dict)
                or not all(isinstance(k, str) and isinstance(v, str) for k, v in item["input_hashes"].items())
            ):
                errors.append(f"{prefix}.input_hashes: expected object mapping string -> string")
            if "producer" in item and not isinstance(item["producer"], str):
                errors.append(f"{prefix}.producer: expected string")
            if "build_id" in item and not isinstance(item["build_id"], str):
                errors.append(f"{prefix}.build_id: expected string")


def validate_stage_manifest_data(data: Any) -> list[str]:
    """Validate parsed stage manifest JSON structure strictly."""
    if not isinstance(data, dict):
        return [f"$: Stage manifest root must be a JSON object, got {type(data).__name__}"]

    errors: list[str] = []
    schema_version = data.get("schema_version")
    if isinstance(schema_version, bool) or schema_version != 1:
        errors.append(f"$.schema_version: expected integer 1, got {schema_version!r}")

    if "kind" in data and data.get("kind") != "stage_manifest":
        errors.append(f"$.kind: expected 'stage_manifest', got {data.get('kind')!r}")

    _validate_stage_map(data.get("stages"), "$.stages", errors)

    if "pending_stages" in data and data.get("pending_stages") is not None:
        _validate_stage_map(data.get("pending_stages"), "$.pending_stages", errors)

    return errors


def load_stage_manifest_strict(path: str | Path) -> ManifestLoadResult:
    """Strictly load and validate ``.practicum-stage-manifest.json``.

    Returns:
    - ``Status.MISSING`` if the file does not exist.
    - ``Status.CORRUPT`` if unreadable, invalid UTF-8/JSON, empty, or structurally invalid.
    - ``Status.PASS`` with ``data`` populated if valid.
    """
    p = Path(path).expanduser()
    if not p.exists():
        msg = f"Stage manifest not found: {p}"
        return ManifestLoadResult(status=Status.MISSING, path=p, errors=[msg], reason=msg)
    if not p.is_file():
        msg = f"Stage manifest path is not a regular file: {p}"
        return ManifestLoadResult(status=Status.CORRUPT, path=p, errors=[msg], reason=msg)

    try:
        raw_bytes = p.read_bytes()
    except OSError as exc:
        msg = f"Unable to read stage manifest '{p.name}': {exc}"
        return ManifestLoadResult(status=Status.CORRUPT, path=p, errors=[msg], reason=msg)

    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        lineno = raw_bytes[: exc.start].count(b"\n") + 1
        last_nl = raw_bytes[: exc.start].rfind(b"\n")
        colno = exc.start - last_nl
        msg = f"Invalid UTF-8 in stage manifest '{p.name}:{lineno}:{colno}': {exc.reason}"
        return ManifestLoadResult(status=Status.CORRUPT, path=p, errors=[msg], reason=msg)

    if not text.strip():
        msg = f"Empty stage manifest file: {p.name}"
        return ManifestLoadResult(status=Status.CORRUPT, path=p, errors=[msg], reason=msg)

    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        msg = f"Invalid JSON in stage manifest '{p.name}:{exc.lineno}:{exc.colno}': {exc.msg}"
        return ManifestLoadResult(status=Status.CORRUPT, path=p, errors=[msg], reason=msg)

    errors = validate_stage_manifest_data(data)
    if errors:
        reason = f"Stage manifest validation failed for '{p.name}': {errors[0]}"
        return ManifestLoadResult(status=Status.CORRUPT, path=p, data=None, errors=errors, reason=reason)

    return ManifestLoadResult(status=Status.PASS, path=p, data=data)


def save_stage_manifest_atomic(
    path: str | Path,
    data: Mapping[str, Any],
    *,
    validate: bool = True,
) -> Path:
    """Atomically write ``.practicum-stage-manifest.json``."""
    target = Path(path).expanduser()
    payload = dict(data)
    if validate:
        errors = validate_stage_manifest_data(payload)
        if errors:
            raise ValueError(
                f"Refusing to save invalid stage manifest '{target.name}': {'; '.join(errors)}"
            )
    return _atomic_write_json(target, payload)


def _normalize_stage_input_rel(root: Path, item: str | Path) -> str:
    raw = Path(item).expanduser()
    if raw.is_absolute():
        try:
            return normalize_rel_path(raw.resolve().relative_to(root).as_posix())
        except ValueError:
            pass
    return normalize_rel_path(item)


def _normalize_stage_artifacts_list(
    root: Path,
    clean_stage: str,
    artifacts: Iterable[Mapping[str, Any] | str | Path],
    build_id: str,
    encoding_mode: str | None = None,
    *,
    allow_missing_target: bool = False,
) -> list[dict[str, Any]]:
    normalized_entries: list[dict[str, Any]] = []
    for item in artifacts:
        if isinstance(item, Mapping):
            raw_path = item.get("path")
            if not raw_path:
                raise ValueError(f"Stage '{clean_stage}' artifact entry is missing 'path'")
            rel = _normalize_stage_input_rel(root, str(raw_path))
            fp = (root / rel).resolve()
            raw_sha = item.get("sha256")
            if isinstance(raw_sha, str) and raw_sha.strip():
                sha_val = raw_sha.strip().lower()
            else:
                sha_val = sha256_file(fp)
            raw_size = item.get("size")
            size_val: int | None
            if isinstance(raw_size, int) and not isinstance(raw_size, bool) and raw_size >= 0:
                size_val = raw_size
            elif fp.is_file():
                size_val = fp.stat().st_size
            elif allow_missing_target:
                size_val = None
            else:
                size_val = fp.stat().st_size
            raw_inputs = item.get("inputs")
            norm_inputs: list[str] = []
            if isinstance(raw_inputs, Iterable) and not isinstance(raw_inputs, (str, bytes)):
                norm_inputs = [_normalize_stage_input_rel(root, inp) for inp in raw_inputs if str(inp).strip()]
            raw_input_hashes = item.get("input_hashes")
            input_hashes: dict[str, str] = {}
            if isinstance(raw_input_hashes, Mapping):
                for k, v in raw_input_hashes.items():
                    if isinstance(v, str) and v.strip():
                        input_hashes[_normalize_stage_input_rel(root, str(k))] = v.strip().lower()
            for inp_rel in norm_inputs:
                if inp_rel not in input_hashes:
                    inp_fp = root / inp_rel
                    if inp_fp.is_file():
                        input_hashes[inp_rel] = sha256_file(inp_fp)

            entry: dict[str, Any] = {
                "path": rel,
                "stage": clean_stage,
                "producer": str(item.get("producer") or ""),
                "inputs": norm_inputs,
                "input_hashes": input_hashes,
                "sha256": sha_val,
                "origin": str(item.get("origin") or "generated").strip().lower(),
                "build_id": str(item.get("build_id") or build_id),
            }
            if size_val is not None:
                entry["size"] = size_val
            if encoding_mode is not None:
                entry["encoding"] = encoding_mode
            elif isinstance(item.get("encoding"), str) and item["encoding"]:
                entry["encoding"] = item["encoding"]
            normalized_entries.append(entry)
        else:
            rel = _normalize_stage_input_rel(root, item)
            built = build_artifact_entry(
                root,
                rel,
                stage=clean_stage,
                encoding=encoding_mode or "utf-8",
                origin="generated",
            )
            built.setdefault("producer", "")
            built.setdefault("inputs", [])
            built.setdefault("input_hashes", {})
            built["build_id"] = build_id
            normalized_entries.append(built)
    return normalized_entries


def record_pending_stage_artifacts(
    ws_root: str | Path,
    stage_name: str,
    artifacts: Iterable[Mapping[str, Any] | str | Path],
    build_id: str,
    encoding_mode: str | None = None,
) -> Path:
    """Pre-write intended stage outputs and exact SHA-256 hashes under ``pending_stages``.

    Must be called BEFORE executing ``os.replace`` into target directories so that
    if the process crashes mid-swap (F04/F07/F08), subsequent ``assess_write()`` calls
    recognize already-landed unmodified outputs as tool-generated while still
    protecting any manual user modifications.
    """
    clean_stage = stage_name.strip()
    if not clean_stage:
        raise ValueError("stage_name must be a non-empty string")
    if not isinstance(build_id, str) or not build_id.strip():
        raise ValueError("build_id must be a non-empty string")

    root = Path(ws_root).expanduser().resolve()
    sm_path = stage_manifest_path(root)
    existing = load_stage_manifest_strict(sm_path)
    if existing.status is Status.CORRUPT:
        raise ValueError(
            f"Refusing to overwrite corrupt stage manifest '{sm_path.name}': {existing.reason}"
        )

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if existing.status is Status.PASS and existing.data is not None:
        payload: dict[str, Any] = dict(existing.data)
        stages: dict[str, Any] = dict(existing.data.get("stages") or {})
        pending_stages: dict[str, Any] = dict(existing.data.get("pending_stages") or {})
    else:
        payload = {"schema_version": 1, "kind": "stage_manifest"}
        stages = {}
        pending_stages = {}

    normalized_entries = _normalize_stage_artifacts_list(
        root,
        clean_stage,
        artifacts,
        build_id,
        encoding_mode=encoding_mode,
        allow_missing_target=True,
    )
    pending_record: dict[str, Any] = {
        "build_id": build_id,
        "updated_at": now_iso,
        "artifacts": normalized_entries,
    }
    if encoding_mode is not None:
        pending_record["encoding_mode"] = encoding_mode
    pending_stages[clean_stage] = pending_record

    payload["schema_version"] = 1
    payload["kind"] = "stage_manifest"
    payload["updated_at"] = now_iso
    payload["stages"] = stages
    payload["pending_stages"] = pending_stages
    return save_stage_manifest_atomic(sm_path, payload, validate=True)


def promote_pending_stage_artifacts(
    ws_root: str | Path,
    stage_name: str,
) -> Path:
    """Atomically promote ``pending_stages[stage_name]`` to ``stages[stage_name]``."""
    clean_stage = stage_name.strip()
    if not clean_stage:
        raise ValueError("stage_name must be a non-empty string")

    root = Path(ws_root).expanduser().resolve()
    sm_path = stage_manifest_path(root)
    existing = load_stage_manifest_strict(sm_path)
    if existing.status is not Status.PASS or existing.data is None:
        raise ValueError(
            f"Cannot promote pending stage '{clean_stage}' from '{sm_path.name}': {existing.reason}"
        )

    pending_stages: dict[str, Any] = dict(existing.data.get("pending_stages") or {})
    if clean_stage not in pending_stages:
        raise ValueError(f"No pending stage record found for '{clean_stage}' in '{sm_path.name}'")

    promoted = dict(pending_stages.pop(clean_stage))
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    promoted["updated_at"] = now_iso

    payload: dict[str, Any] = dict(existing.data)
    stages: dict[str, Any] = dict(existing.data.get("stages") or {})
    stages[clean_stage] = promoted

    payload["schema_version"] = 1
    payload["kind"] = "stage_manifest"
    payload["updated_at"] = now_iso
    if isinstance(promoted.get("build_id"), str) and promoted["build_id"].strip():
        payload["last_build_id"] = promoted["build_id"]
    if isinstance(promoted.get("encoding_mode"), str) and promoted["encoding_mode"].strip():
        payload["encoding_mode"] = promoted["encoding_mode"]
    payload["stages"] = stages
    if pending_stages:
        payload["pending_stages"] = pending_stages
    else:
        payload.pop("pending_stages", None)
    return save_stage_manifest_atomic(sm_path, payload, validate=True)


def clear_pending_stage_artifacts(
    ws_root: str | Path,
    stage_name: str,
) -> Path | None:
    """Clear ``pending_stages[stage_name]`` when a stage aborts before landing files."""
    clean_stage = stage_name.strip()
    if not clean_stage:
        raise ValueError("stage_name must be a non-empty string")

    root = Path(ws_root).expanduser().resolve()
    sm_path = stage_manifest_path(root)
    existing = load_stage_manifest_strict(sm_path)
    if existing.status is Status.MISSING:
        return None
    if existing.status is Status.CORRUPT or existing.data is None:
        raise ValueError(
            f"Refusing to mutate corrupt stage manifest '{sm_path.name}': {existing.reason}"
        )

    pending_stages: dict[str, Any] = dict(existing.data.get("pending_stages") or {})
    if clean_stage not in pending_stages:
        return sm_path

    pending_stages.pop(clean_stage, None)
    payload: dict[str, Any] = dict(existing.data)
    payload["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if pending_stages:
        payload["pending_stages"] = pending_stages
    else:
        payload.pop("pending_stages", None)
    return save_stage_manifest_atomic(sm_path, payload, validate=True)


def record_stage_artifacts(
    ws_root: str | Path,
    stage_name: str,
    artifacts: Iterable[Mapping[str, Any] | str | Path],
    build_id: str,
    encoding_mode: str | None = None,
) -> Path:
    """Record a succeeded build stage's artifacts in ``.practicum-stage-manifest.json``.

    Independent of the release manifest ``build_manifest.json``: partial builds
    (e.g. ``--only ppt``) and succeeded stages before a later failure are recorded
    here immediately so retries can safely update unmodified tool outputs while
    ``build_manifest.json`` stays absent or on the previous full release.
    """
    clean_stage = stage_name.strip()
    if not clean_stage:
        raise ValueError("stage_name must be a non-empty string")
    if not isinstance(build_id, str) or not build_id.strip():
        raise ValueError("build_id must be a non-empty string")

    root = Path(ws_root).expanduser().resolve()
    sm_path = stage_manifest_path(root)
    existing = load_stage_manifest_strict(sm_path)
    if existing.status is Status.CORRUPT:
        raise ValueError(
            f"Refusing to overwrite corrupt stage manifest '{sm_path.name}': {existing.reason}"
        )

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if existing.status is Status.PASS and existing.data is not None:
        payload: dict[str, Any] = dict(existing.data)
        stages: dict[str, Any] = dict(existing.data.get("stages") or {})
        pending_stages: dict[str, Any] = dict(existing.data.get("pending_stages") or {})
    else:
        payload = {"schema_version": 1, "kind": "stage_manifest"}
        stages = {}
        pending_stages = {}

    normalized_entries = _normalize_stage_artifacts_list(
        root,
        clean_stage,
        artifacts,
        build_id,
        encoding_mode=encoding_mode,
        allow_missing_target=False,
    )

    stage_record: dict[str, Any] = {
        "build_id": build_id,
        "updated_at": now_iso,
        "artifacts": normalized_entries,
    }
    if encoding_mode is not None:
        stage_record["encoding_mode"] = encoding_mode
    stages[clean_stage] = stage_record
    pending_stages.pop(clean_stage, None)

    payload["schema_version"] = 1
    payload["kind"] = "stage_manifest"
    payload["updated_at"] = now_iso
    payload["last_build_id"] = build_id
    if encoding_mode is not None:
        payload["encoding_mode"] = encoding_mode
    payload["stages"] = stages
    if pending_stages:
        payload["pending_stages"] = pending_stages
    else:
        payload.pop("pending_stages", None)
    return save_stage_manifest_atomic(sm_path, payload, validate=True)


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
