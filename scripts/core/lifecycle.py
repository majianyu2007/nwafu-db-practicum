"""Unified artifact lifecycle, safe deletion guards, delivery decisions, and diagram spec discovery.

Single authoritative source of truth for:
1. P0-01 Safe deletion of previously generated artifacts (all 5 strict conditions).
2. P0-02 Deliverable directory write-boundary enforcement (builders may never touch ``交付成品/``).
3. P1-03 Unified stage delivery decision table (PASS / SKIPPED / imported / FAIL).
4. P2-05/P2-06 Unified diagram spec discovery covering ``specs/{tfd,dfd,er}/*.json`` and
   external bundles ``specs/{tfd,dfd,er}_bundle.json``.
5. T43 Course config SHA-256 helper.
"""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .course_config import CourseConfig, load_course_config
from .manifest import ManifestLoadResult, load_manifest_strict, sha256_file, validate_manifest_data
from .status import Status
from .workspace import WorkspaceSecurityError, ensure_within_workspace

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_JSON_SCHEMA_MOD_PATH = REPO_ROOT / "scripts" / "qa" / "json_schema.py"
_JSON_SCHEMA_CACHE: Any = None

DEFAULT_SPEC_DIRS: dict[str, str] = {
    "tfd_dir": "specs/tfd",
    "dfd_dir": "specs/dfd",
    "er_dir": "specs/er",
}

DIAGRAM_MODES: tuple[str, ...] = ("tfd", "dfd", "er")

# Stage delivery decisions (P1-03)
DECISION_DELIVER_FRESH = "DELIVER_FRESH"
DECISION_DELIVER_IMPORTED = "DELIVER_IMPORTED"
DECISION_SKIP_NO_DELIVERY = "SKIP_NO_DELIVERY"
DECISION_BLOCK_COMMIT = "BLOCK_COMMIT"


def _load_json_schema_mod() -> Any:
    global _JSON_SCHEMA_CACHE
    if _JSON_SCHEMA_CACHE is not None:
        return _JSON_SCHEMA_CACHE
    spec = importlib.util.spec_from_file_location("_nwafu_qa_json_schema_lifecycle", _JSON_SCHEMA_MOD_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load json_schema module: {_JSON_SCHEMA_MOD_PATH}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    _JSON_SCHEMA_CACHE = mod
    return mod


def _norm_rel(path: str | Path) -> str:
    return Path(path).as_posix().lstrip("./")


def is_inside_deliverables(rel_path: str | Path, deliverables_dir: str | Path) -> bool:
    """Return True if ``rel_path`` equals or resides inside ``deliverables_dir``."""
    rel = _norm_rel(rel_path).rstrip("/")
    deliv = _norm_rel(deliverables_dir).rstrip("/")
    if not deliv:
        return False
    return rel == deliv or rel.startswith(deliv + "/")


def compute_course_config_sha256(config: CourseConfig | None = None) -> str:
    """Return SHA-256 hex digest of the active ``course.yaml`` file."""
    cfg = config if config is not None else load_course_config()
    if cfg.source_path is None or not cfg.source_path.is_file():
        raise FileNotFoundError(f"Course config file not found: {cfg.source_path}")
    return sha256_file(cfg.source_path)


def collect_manifest_entries(manifest_data: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Merge ``dist_files`` and ``artifacts`` entries keyed by normalized POSIX relative path."""
    merged: dict[str, dict[str, Any]] = {}

    dist_files = manifest_data.get("dist_files")
    if isinstance(dist_files, list):
        for item in dist_files:
            if not isinstance(item, dict) or not item.get("path"):
                continue
            rel = _norm_rel(str(item["path"]))
            entry = dict(item)
            entry["path"] = rel
            merged[rel] = entry
    elif isinstance(dist_files, dict):
        for key, item in dist_files.items():
            if not isinstance(item, dict):
                continue
            rel = _norm_rel(str(key))
            entry = dict(item)
            entry["path"] = rel
            merged[rel] = entry

    artifacts = manifest_data.get("artifacts")
    if isinstance(artifacts, list):
        for item in artifacts:
            if not isinstance(item, dict) or not item.get("path"):
                continue
            rel = _norm_rel(str(item["path"]))
            if rel in merged:
                merged[rel].update(item)
                merged[rel]["path"] = rel
            else:
                entry = dict(item)
                entry["path"] = rel
                merged[rel] = entry

    return merged


def _resolve_valid_manifest(
    prev_manifest: ManifestLoadResult | Mapping[str, Any] | Path | str | None,
) -> tuple[Mapping[str, Any] | None, str, str]:
    """Validate historical ``build_manifest.json`` input.

    Returns ``(data_or_None, error_code, error_reason)``.
    """
    if prev_manifest is None:
        return None, "MANIFEST_MISSING", "Historical build_manifest.json is missing"
    if isinstance(prev_manifest, (Path, str)):
        res = load_manifest_strict(prev_manifest)
        if res.status is Status.MISSING:
            return None, "MANIFEST_MISSING", res.reason or "Historical build_manifest.json is missing"
        if res.status is not Status.PASS or res.data is None:
            return None, "MANIFEST_INVALID", res.reason or "Historical build_manifest.json is corrupt or invalid"
        return res.data, "", ""
    if isinstance(prev_manifest, ManifestLoadResult):
        if prev_manifest.status is Status.MISSING:
            return None, "MANIFEST_MISSING", prev_manifest.reason or "Historical build_manifest.json is missing"
        if prev_manifest.status is not Status.PASS or prev_manifest.data is None:
            return None, "MANIFEST_INVALID", prev_manifest.reason or "Historical build_manifest.json is corrupt or invalid"
        return prev_manifest.data, "", ""
    if isinstance(prev_manifest, Mapping):
        errors = validate_manifest_data(dict(prev_manifest))
        if errors:
            return None, "MANIFEST_INVALID", f"Historical build_manifest.json failed schema validation: {errors[0]}"
        return prev_manifest, "", ""
    return None, "MANIFEST_INVALID", f"Unsupported manifest object type: {type(prev_manifest).__name__}"


@dataclass(frozen=True)
class RemovalDecision:
    """Outcome of evaluating whether a historical file may be safely removed."""

    allowed: bool
    code: str
    reason: str
    entry: dict[str, Any] | None = None


def _input_exists_in_workspace(ws_root: Path, inp_rel: str) -> bool:
    try:
        fp = ensure_within_workspace(inp_rel, ws_root, allow_root=False)
    except WorkspaceSecurityError:
        return True  # Conservative: refuse deletion if input path is invalid/ambiguous
    return fp.exists()


def assess_generated_removal(
    ws_root: str | Path,
    rel_path: str | Path,
    prev_manifest: ManifestLoadResult | Mapping[str, Any] | Path | str | None,
    *,
    primary_inputs: Iterable[str | Path] | None = None,
) -> RemovalDecision:
    """Strictly evaluate all 5 P0-01 conditions before allowing deletion of an old output.

    All 5 conditions MUST hold simultaneously:
      1) Historical ``build_manifest.json`` exists and is schema-valid.
      2) ``rel_path`` is explicitly registered in that historical manifest.
      3) ``entry.get("origin") == "generated"``.
      4) Current file exists as a regular non-symlink inside ``ws_root`` and its
         SHA-256 equals ``entry["sha256"]`` (detecting any user manual edit).
      5) Its recorded ``inputs`` source file(s) have genuinely been deleted.
    """
    root = Path(ws_root).expanduser().resolve()
    rel = _norm_rel(rel_path)

    # Condition 1: Valid historical manifest
    data, m_code, m_reason = _resolve_valid_manifest(prev_manifest)
    if data is None:
        return RemovalDecision(False, m_code, f"Preserved '{rel}': {m_reason}")

    # Condition 2: Registered in historical manifest
    entries = collect_manifest_entries(data)
    entry = entries.get(rel)
    if entry is None:
        return RemovalDecision(
            False,
            "UNREGISTERED",
            f"Preserved '{rel}': not registered in historical build_manifest.json",
        )

    # Condition 3: Explicitly marked as tool-generated
    origin = str(entry.get("origin") or "").strip().lower()
    if origin != "generated":
        return RemovalDecision(
            False,
            "NOT_GENERATED",
            f"Preserved '{rel}': origin is '{origin or 'unspecified'}', not 'generated'",
            entry=entry,
        )

    # Condition 4: Regular file inside workspace & unmodified SHA-256
    try:
        raw_fp = root / rel
        if raw_fp.is_symlink():
            return RemovalDecision(
                False,
                "SYMLINK_REJECTED",
                f"Preserved '{rel}': path is a symlink",
                entry=entry,
            )
        fp = ensure_within_workspace(rel, root, allow_root=False)
    except WorkspaceSecurityError as exc:
        return RemovalDecision(False, "PATH_ESCAPE", f"Preserved '{rel}': {exc}", entry=entry)

    if not fp.exists() or not fp.is_file():
        return RemovalDecision(False, "FILE_MISSING", f"Skipped '{rel}': file does not exist", entry=entry)

    expected_sha = entry.get("sha256")
    if not isinstance(expected_sha, str) or not expected_sha.strip():
        return RemovalDecision(
            False,
            "MISSING_RECORDED_SHA256",
            f"Preserved '{rel}': historical manifest entry lacks recorded SHA-256",
            entry=entry,
        )

    actual_sha = sha256_file(fp)
    if actual_sha.lower() != expected_sha.strip().lower():
        return RemovalDecision(
            False,
            "USER_MODIFIED",
            f"Conflict: preserved user-modified '{rel}' (SHA-256 differs from build_manifest.json)",
            entry=entry,
        )

    # Condition 5: Recorded source inputs have genuinely been deleted
    raw_inputs = entry.get("inputs")
    if not isinstance(raw_inputs, list) or not raw_inputs:
        return RemovalDecision(
            False,
            "MISSING_INPUT_PROVENANCE",
            f"Preserved '{rel}': historical manifest entry lacks recorded inputs provenance",
            entry=entry,
        )

    norm_inputs = [_norm_rel(str(i)) for i in raw_inputs if str(i).strip()]
    if not norm_inputs:
        return RemovalDecision(
            False,
            "MISSING_INPUT_PROVENANCE",
            f"Preserved '{rel}': historical manifest entry has empty inputs list",
            entry=entry,
        )

    if primary_inputs is not None:
        check_inputs = [_norm_rel(p) for p in primary_inputs if str(p).strip()]
        if not check_inputs:
            return RemovalDecision(
                False,
                "INPUT_STILL_EXISTS",
                f"Preserved '{rel}': no deleted primary input specified",
                entry=entry,
            )
        # Ensure specified primary inputs are actually recorded inputs for this artifact
        input_set = set(norm_inputs)
        if not all(ci in input_set for ci in check_inputs):
            return RemovalDecision(
                False,
                "INPUT_MISMATCH",
                f"Preserved '{rel}': primary input mismatch against recorded provenance",
                entry=entry,
            )
    else:
        producer = str(entry.get("producer") or "")
        if producer == "build_pptx.py" and len(norm_inputs) > 1:
            # Exclude auxiliary specs/project_facts.json when a deck input is recorded
            non_facts = [i for i in norm_inputs if not i.lower().endswith("project_facts.json")]
            check_inputs = non_facts if non_facts else norm_inputs
        else:
            check_inputs = norm_inputs

    still_present = [inp for inp in check_inputs if _input_exists_in_workspace(root, inp)]
    if still_present:
        return RemovalDecision(
            False,
            "INPUT_STILL_EXISTS",
            f"Preserved '{rel}': source input(s) still exist: {', '.join(still_present[:4])}",
            entry=entry,
        )

    return RemovalDecision(
        True,
        "SAFE_TO_REMOVE",
        f"Safe to remove unmodified generated artifact '{rel}' (source input deleted)",
        entry=entry,
    )


def can_safely_remove_generated(
    ws_root: str | Path,
    rel_path: str | Path,
    prev_manifest: ManifestLoadResult | Mapping[str, Any] | Path | str | None,
    *,
    primary_inputs: Iterable[str | Path] | None = None,
) -> bool:
    """Authoritative P0-01 boolean guard for removing a previously generated output."""
    return assess_generated_removal(
        ws_root,
        rel_path,
        prev_manifest,
        primary_inputs=primary_inputs,
    ).allowed


def safe_remove_generated_for_stage(
    ws_root: str | Path,
    rel_path: str | Path,
    prev_manifest: ManifestLoadResult | Mapping[str, Any] | Path | str | None,
    *,
    deliverables_dir: str | Path,
    allowed_roots: Sequence[str | Path],
    primary_inputs: Iterable[str | Path] | None = None,
) -> RemovalDecision:
    """Safely delete an orphaned generated artifact inside a builder's own output directory.

    Enforces BOTH:
    - P0-02 write-boundary: NEVER touches ``deliverables_dir`` and ONLY touches ``allowed_roots``.
    - P0-01 all 5 strict conditions via ``assess_generated_removal``.
    """
    root = Path(ws_root).expanduser().resolve()
    rel = _norm_rel(rel_path)

    # Hard P0-02 boundary: non-deliverable builders may NEVER delete from 交付成品/
    if is_inside_deliverables(rel, deliverables_dir):
        return RemovalDecision(
            False,
            "DELIVERABLES_BOUNDARY",
            f"Refused to touch deliverable '{rel}' from non-deliverables build stage",
        )

    norm_roots = [_norm_rel(r).rstrip("/") for r in allowed_roots if _norm_rel(r).rstrip("/")]
    if not any(rel == r or rel.startswith(r + "/") for r in norm_roots):
        return RemovalDecision(
            False,
            "OUTSIDE_STAGE_OUTPUT_DIR",
            f"Refused to delete '{rel}': outside stage output dir(s) {', '.join(norm_roots)}",
        )

    decision = assess_generated_removal(
        root,
        rel,
        prev_manifest,
        primary_inputs=primary_inputs,
    )
    if not decision.allowed:
        return decision

    fp = ensure_within_workspace(rel, root, allow_root=False)
    fp.unlink()
    return RemovalDecision(
        True,
        "REMOVED",
        f"Removed obsolete generated artifact '{rel}'",
        entry=decision.entry,
    )


def resolve_stage_delivery_decision(
    stage_name: str,
    stage_res: Mapping[str, Any] | None,
    *,
    origin: str = "generated",
) -> str:
    """Unified P1-03 stage delivery decision table.

    - ``PASS`` -> ``DELIVER_FRESH`` (deliver only explicitly emitted artifacts)
    - ``SKIPPED`` with ``origin == "imported"`` -> ``DELIVER_IMPORTED``
    - ``SKIPPED`` otherwise -> ``SKIP_NO_DELIVERY`` (never reuse historical generated outputs)
    - ``FAIL`` / ``STALE`` / ``CORRUPT`` / etc. -> ``BLOCK_COMMIT`` (preserve previous 交付成品/)
    """
    _ = stage_name
    if stage_res is None:
        return DECISION_DELIVER_IMPORTED if origin.strip().lower() == "imported" else DECISION_SKIP_NO_DELIVERY

    raw_status = str(stage_res.get("status") or "").strip().upper()
    if raw_status == Status.PASS.value:
        return DECISION_DELIVER_FRESH
    if raw_status == Status.SKIPPED.value:
        if origin.strip().lower() == "imported":
            return DECISION_DELIVER_IMPORTED
        return DECISION_SKIP_NO_DELIVERY
    return DECISION_BLOCK_COMMIT


# ---------------------------------------------------------------------------
# Unified Diagram Spec Discovery (P2-05 & P2-06)
# ---------------------------------------------------------------------------
def is_bundle_spec(path: Path, data: Any | None = None) -> bool:
    """Return True if a JSON file is a multi-page bundle spec (``*_bundle.json`` or ``pages`` list)."""
    stem = path.stem.lower()
    if stem.endswith("_bundle") or stem == "bundle":
        return True
    if data is None:
        res = _load_json_schema_mod().load_json_strict(path)
        data = res.data if res.status == "READY" else None
    return isinstance(data, dict) and isinstance(data.get("pages"), list)


def _list_dir_json(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir() if p.is_file() and p.suffix.lower() == ".json")


@dataclass
class DiagramModeSpecs:
    """Discovered specs for one diagram mode (``tfd`` / ``dfd`` / ``er``)."""

    mode: str
    spec_dir: Path
    external_bundle: Path | None
    dir_singles: list[Path] = field(default_factory=list)
    dir_bundles: list[Path] = field(default_factory=list)
    invalid_dir_files: list[Path] = field(default_factory=list)

    @property
    def active_files(self) -> list[Path]:
        """Authoritative active spec file(s) for QA/building (dir singles > dir bundles > external bundle)."""
        if self.invalid_dir_files:
            return list(self.invalid_dir_files) + list(self.dir_singles) + list(self.dir_bundles)
        if self.dir_singles:
            return list(self.dir_singles)
        if self.dir_bundles:
            return list(self.dir_bundles)
        if self.external_bundle is not None:
            return [self.external_bundle]
        return []

    @property
    def all_files(self) -> list[Path]:
        """All existing JSON spec files (dir files + external bundle) for source hashing."""
        found: list[Path] = list(self.dir_singles) + list(self.dir_bundles) + list(self.invalid_dir_files)
        if self.external_bundle is not None:
            found.append(self.external_bundle)
        seen: set[Path] = set()
        unique: list[Path] = []
        for p in sorted(found):
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                unique.append(p)
        return unique

    @property
    def uses_external_bundle(self) -> bool:
        return not self.dir_singles and not self.dir_bundles and not self.invalid_dir_files and self.external_bundle is not None

    @property
    def has_specs(self) -> bool:
        return bool(self.active_files)


@dataclass
class DiagramSpecs:
    """Unified TFD/DFD/ER diagram spec discovery result."""

    tfd: DiagramModeSpecs
    dfd: DiagramModeSpecs
    er: DiagramModeSpecs

    def by_mode(self, mode: str) -> DiagramModeSpecs:
        if mode == "tfd":
            return self.tfd
        if mode == "dfd":
            return self.dfd
        if mode == "er":
            return self.er
        raise ValueError(f"Unknown diagram mode: {mode!r}")

    def all_mode_specs(self) -> tuple[DiagramModeSpecs, DiagramModeSpecs, DiagramModeSpecs]:
        return (self.tfd, self.dfd, self.er)

    def all_files(self) -> list[Path]:
        files: list[Path] = []
        for ms in self.all_mode_specs():
            files.extend(ms.all_files)
        return sorted(dict.fromkeys(files))

    def all_rel_paths(self, ws_root: str | Path) -> list[str]:
        root = Path(ws_root).expanduser().resolve()
        return sorted(dict.fromkeys(p.resolve().relative_to(root).as_posix() for p in self.all_files()))


def _extract_spec_paths(cfg: Mapping[str, Any] | None) -> dict[str, str]:
    paths = dict(DEFAULT_SPEC_DIRS)
    if cfg is None:
        return paths
    candidate = cfg.get("paths") if isinstance(cfg.get("paths"), Mapping) else cfg
    for key in ("tfd_dir", "dfd_dir", "er_dir"):
        val = candidate.get(key)
        if isinstance(val, str) and val.strip():
            paths[key] = val.strip()
    return paths


def discover_diagram_specs(
    ws_root: str | Path,
    cfg: Mapping[str, Any] | None = None,
) -> DiagramSpecs:
    """Discover all TFD, DFD, and ER specs uniformly (directories + external ``*_bundle.json``)."""
    root = Path(ws_root).expanduser().resolve()
    paths = _extract_spec_paths(cfg)
    json_mod = _load_json_schema_mod()
    results: dict[str, DiagramModeSpecs] = {}

    for mode in DIAGRAM_MODES:
        spec_dir = root / paths[f"{mode}_dir"]
        ext_bundle_cand = spec_dir.parent / f"{mode}_bundle.json"
        ext_bundle = ext_bundle_cand if ext_bundle_cand.is_file() else None

        dir_singles: list[Path] = []
        dir_bundles: list[Path] = []
        invalid_dir_files: list[Path] = []

        for jf in _list_dir_json(spec_dir):
            res = json_mod.load_json_strict(jf)
            if res.status != "READY" or not isinstance(res.data, dict):
                invalid_dir_files.append(jf)
                continue
            if is_bundle_spec(jf, res.data):
                dir_bundles.append(jf)
            else:
                dir_singles.append(jf)

        results[mode] = DiagramModeSpecs(
            mode=mode,
            spec_dir=spec_dir,
            external_bundle=ext_bundle,
            dir_singles=dir_singles,
            dir_bundles=dir_bundles,
            invalid_dir_files=invalid_dir_files,
        )

    return DiagramSpecs(tfd=results["tfd"], dfd=results["dfd"], er=results["er"])
