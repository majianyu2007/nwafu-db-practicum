"""Independent artifact integrity verification for build and release gates."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .manifest import ManifestLoadResult, load_manifest_strict, sha256_file
from .status import Status, aggregate_status
from .workspace import (
    MANAGED_MARKER,
    WorkspaceSecurityError,
    ensure_within_workspace,
    normalize_rel_path,
)

REQUIRED_RELEASE_SUBDIRS: tuple[str, ...] = (
    "01-需求分析",
    "02-概念设计",
    "03-Oracle实施",
    "04-论文与汇报",
)

ZIP_CHECK_SUFFIXES: frozenset[str] = frozenset({".xlsx", ".pptx", ".docx"})
_IGNORED_FILES: frozenset[str] = frozenset({MANAGED_MARKER, ".DS_Store", "Thumbs.db", "desktop.ini"})


@dataclass(frozen=True)
class IntegrityIssue:
    """Single integrity finding linked to a canonical Status."""

    status: Status
    code: str
    path: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {
            "status": self.status.value,
            "code": self.code,
            "path": self.path,
            "message": self.message,
        }


@dataclass
class IntegrityReport:
    """Aggregated integrity verification result."""

    status: Status
    profile: str
    checked_count: int = 0
    issues: list[IntegrityIssue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status is Status.PASS

    def summary(self) -> str:
        if self.status is Status.PASS:
            return f"PASS: verified {self.checked_count} artifact(s) ({self.profile})"
        if not self.issues:
            return f"{self.status.value}: checked {self.checked_count} artifact(s) ({self.profile})"
        first = self.issues[0]
        return f"{self.status.value}: {len(self.issues)} issue(s) — [{first.code}] {first.path}: {first.message}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "profile": self.profile,
            "checked_count": self.checked_count,
            "issues": [issue.to_dict() for issue in self.issues],
        }


def verify_zip_integrity(path: Path) -> str | None:
    """Verify OOXML ZIP container structure (``.xlsx`` / ``.pptx`` / ``.docx``).

    Returns None when valid, or an error description when corrupt.
    """
    try:
        if not zipfile.is_zipfile(path):
            return "File is not a valid ZIP archive"
        with zipfile.ZipFile(path, "r") as zf:
            bad_member = zf.testzip()
            if bad_member is not None:
                return f"Corrupt ZIP member '{bad_member}' (CRC mismatch)"
    except (zipfile.BadZipFile, OSError, zlib.error, ValueError) as exc:
        return f"ZIP integrity check failed: {exc}"
    return None


_XLSX_PLACEHOLDER_RE = re.compile(r"^[-–—−\s]+$")
_DD_EXPECTED_SHEETS: tuple[str, ...] = ("数据项", "数据结构", "数据流", "数据存储", "数据处理")
_DD_XLSX_FILENAMES: frozenset[str] = frozenset({"数据字典.xlsx", "dd_tables.xlsx"})


def _xml_local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _load_xlsx_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    try:
        root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    except (ET.ParseError, KeyError):
        return []
    strings: list[str] = []
    for si in root:
        if _xml_local_name(si.tag) != "si":
            continue
        texts = [elem.text or "" for elem in si.iter() if _xml_local_name(elem.tag) == "t"]
        strings.append("".join(texts))
    return strings


def _extract_xlsx_cell_text(cell: ET.Element, shared_strings: list[str]) -> str:
    ctype = cell.attrib.get("t", "")
    if ctype == "inlineStr":
        return "".join(elem.text or "" for elem in cell.iter() if _xml_local_name(elem.tag) == "t")
    if ctype == "s":
        for child in cell:
            if _xml_local_name(child.tag) == "v" and child.text is not None:
                raw = child.text.strip()
                if raw.isdigit():
                    idx = int(raw)
                    if 0 <= idx < len(shared_strings):
                        return shared_strings[idx]
                return raw
        return ""
    for child in cell:
        ln = _xml_local_name(child.tag)
        if ln in ("v", "f") and child.text is not None:
            return child.text
    return ""


def _resolve_xlsx_sheets(zf: zipfile.ZipFile) -> tuple[list[tuple[str, str]], str | None]:
    names = set(zf.namelist())
    if "xl/workbook.xml" not in names:
        return [], "XLSX missing required xl/workbook.xml"
    try:
        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
    except ET.ParseError as exc:
        return [], f"XLSX xl/workbook.xml is malformed XML: {exc}"

    rels_map: dict[str, str] = {}
    if "xl/_rels/workbook.xml.rels" in names:
        try:
            rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rels_root:
                if _xml_local_name(rel.tag) != "Relationship":
                    continue
                rid = rel.attrib.get("Id", "")
                target = rel.attrib.get("Target", "").lstrip("/")
                if rid and target:
                    rels_map[rid] = target if target.startswith("xl/") else f"xl/{target}"
        except ET.ParseError as exc:
            return [], f"XLSX xl/_rels/workbook.xml.rels is malformed XML: {exc}"

    sheets: list[tuple[str, str]] = []
    sheet_idx = 0
    for elem in wb_root.iter():
        if _xml_local_name(elem.tag) != "sheet":
            continue
        sheet_idx += 1
        sname = elem.attrib.get("name", f"Sheet{sheet_idx}")
        rid = ""
        for k, v in elem.attrib.items():
            if _xml_local_name(k) == "id":
                rid = v
                break
        target = rels_map.get(rid, f"xl/worksheets/sheet{sheet_idx}.xml")
        sheets.append((sname, target))

    if not sheets:
        ws_files = sorted(n for n in names if n.startswith("xl/worksheets/") and n.endswith(".xml"))
        if not ws_files:
            return [], "XLSX workbook contains no worksheets"
        sheets = [(Path(wf).stem, wf) for wf in ws_files]
    return sheets, None


def verify_xlsx_content_integrity(path: Path) -> str | None:
    """Verify `.xlsx` has valid non-empty worksheets with >= 1 substantive data row beyond the header.

    Returns None when valid, or an error description when invalid/empty/header-only.
    """
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            sheets, err = _resolve_xlsx_sheets(zf)
            if err is not None:
                return err

            if path.name in _DD_XLSX_FILENAMES:
                actual_names = {s for s, _ in sheets}
                missing = [s for s in _DD_EXPECTED_SHEETS if s not in actual_names]
                if missing:
                    return f"DD XLSX missing expected worksheet(s): {', '.join(missing)}"

            shared_strings = _load_xlsx_shared_strings(zf)
            for sname, target in sheets:
                if target not in names:
                    return f"XLSX worksheet '{sname}' target '{target}' not found in archive"
                try:
                    ws_root = ET.fromstring(zf.read(target))
                except ET.ParseError as exc:
                    return f"XLSX worksheet '{sname}' ({target}) is malformed XML: {exc}"

                non_empty_rows: list[list[str]] = []
                for row_elem in ws_root.iter():
                    if _xml_local_name(row_elem.tag) != "row":
                        continue
                    vals = [
                        _extract_xlsx_cell_text(c, shared_strings).strip()
                        for c in row_elem
                        if _xml_local_name(c.tag) == "c"
                    ]
                    if any(v for v in vals):
                        non_empty_rows.append(vals)

                if not non_empty_rows:
                    return f"XLSX worksheet '{sname}' is completely empty"
                if len(non_empty_rows) < 2:
                    return f"XLSX worksheet '{sname}' has header only (0 data rows)"

                # Reject worksheets where every data row consists solely of blank/dash placeholders
                data_rows = non_empty_rows[1:]
                has_substantive_cell = any(
                    v and not _XLSX_PLACEHOLDER_RE.match(v)
                    for r in data_rows
                    for v in r
                )
                if not has_substantive_cell:
                    return f"XLSX worksheet '{sname}' contains only placeholder dashes in data rows"
    except (zipfile.BadZipFile, OSError, zlib.error, ValueError) as exc:
        return f"XLSX content integrity check failed: {exc}"
    return None


def _collect_entries(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Merge ``artifacts`` and ``dist_files`` entries keyed by normalized POSIX path."""
    merged: dict[str, dict[str, Any]] = {}

    dist_files = data.get("dist_files")
    if isinstance(dist_files, list):
        for item in dist_files:
            if not isinstance(item, dict) or not item.get("path"):
                continue
            rel = normalize_rel_path(str(item["path"]))
            entry = dict(item)
            entry["path"] = rel
            merged[rel] = entry
    elif isinstance(dist_files, dict):
        for key, item in dist_files.items():
            if not isinstance(item, dict):
                continue
            rel = normalize_rel_path(str(key))
            entry = dict(item)
            entry["path"] = rel
            merged[rel] = entry

    artifacts = data.get("artifacts")
    if isinstance(artifacts, list):
        for item in artifacts:
            if not isinstance(item, dict) or not item.get("path"):
                continue
            rel = normalize_rel_path(str(item["path"]))
            if rel in merged:
                merged[rel].update(item)
                merged[rel]["path"] = rel
            else:
                entry = dict(item)
                entry["path"] = rel
                merged[rel] = entry

    return list(merged.values())


def _dir_has_real_file(directory: Path) -> bool:
    for entry in directory.rglob("*"):
        if entry.is_file() and entry.name not in _IGNORED_FILES:
            return True
    return False


def _resolve_manifest_input(
    manifest: ManifestLoadResult | Mapping[str, Any] | Path | str | None,
) -> tuple[Mapping[str, Any] | None, IntegrityIssue | None]:
    if manifest is None:
        return None, IntegrityIssue(
            status=Status.MISSING,
            code="MANIFEST-MISSING",
            path="build_manifest.json",
            message="Build manifest was not provided or is missing",
        )
    if isinstance(manifest, (Path, str)):
        res = load_manifest_strict(manifest)
        if res.status is not Status.PASS:
            code = "MANIFEST-MISSING" if res.status is Status.MISSING else "MANIFEST-CORRUPT"
            return None, IntegrityIssue(
                status=res.status,
                code=code,
                path=str(res.path),
                message=res.reason or f"Manifest status is {res.status.value}",
            )
        return res.data, None
    if isinstance(manifest, ManifestLoadResult):
        if manifest.status is not Status.PASS or manifest.data is None:
            code = "MANIFEST-MISSING" if manifest.status is Status.MISSING else "MANIFEST-CORRUPT"
            return None, IntegrityIssue(
                status=manifest.status if manifest.status is not Status.PASS else Status.CORRUPT,
                code=code,
                path=str(manifest.path),
                message=manifest.reason or f"Manifest status is {manifest.status.value}",
            )
        return manifest.data, None
    if isinstance(manifest, Mapping):
        return manifest, None
    return None, IntegrityIssue(
        status=Status.CORRUPT,
        code="MANIFEST-CORRUPT",
        path="<manifest>",
        message=f"Unsupported manifest object type: {type(manifest).__name__}",
    )


def _check_sql_dist_unregistered(
    root: Path,
    sql_dist_dir: str | Path,
) -> tuple[list[IntegrityIssue], list[Status]]:
    """Verify no unregistered ``.sql`` files exist alongside ``sql_manifest.json`` (T37)."""
    issues: list[IntegrityIssue] = []
    statuses: list[Status] = []
    try:
        sql_dist_path = ensure_within_workspace(sql_dist_dir, root, allow_root=False)
    except WorkspaceSecurityError:
        return issues, statuses
    sql_manifest_path = sql_dist_path / "sql_manifest.json"
    if not sql_manifest_path.is_file():
        return issues, statuses

    try:
        raw_text = sql_manifest_path.read_text(encoding="utf-8-sig")
        sm_data = json.loads(raw_text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        rel_sm = sql_manifest_path.resolve().relative_to(root).as_posix()
        issue = IntegrityIssue(Status.CORRUPT, "SQL-MANIFEST-CORRUPT", rel_sm, f"Corrupt sql_manifest.json: {exc}")
        return [issue], [issue.status]

    if not isinstance(sm_data, dict):
        rel_sm = sql_manifest_path.resolve().relative_to(root).as_posix()
        issue = IntegrityIssue(Status.CORRUPT, "SQL-MANIFEST-CORRUPT", rel_sm, "sql_manifest.json root must be an object")
        return [issue], [issue.status]

    registered_sql: set[str] = set()
    dist_files = sm_data.get("dist_files")
    if isinstance(dist_files, dict):
        for key in dist_files:
            registered_sql.add(normalize_rel_path(str(key)))
    elif isinstance(dist_files, list):
        for item in dist_files:
            if isinstance(item, dict) and item.get("path"):
                registered_sql.add(normalize_rel_path(str(item["path"])))

    sql_dist_rel = sql_dist_path.resolve().relative_to(root).as_posix().rstrip("/")
    actual_sql: set[str] = set()
    for fp in sorted(sql_dist_path.rglob("*.sql")):
        if not fp.is_file() and not fp.is_symlink():
            continue
        if fp.name in _IGNORED_FILES:
            continue
        actual_sql.add(fp.relative_to(sql_dist_path).as_posix())

    for extra in sorted(actual_sql - registered_sql):
        rel_extra = f"{sql_dist_rel}/{extra}"
        issue = IntegrityIssue(
            Status.MODIFIED,
            "SQL-DIST-UNREGISTERED",
            rel_extra,
            f"Unregistered SQL file in {sql_dist_rel}/ is not listed in sql_manifest.json",
        )
        issues.append(issue)
        statuses.append(issue.status)

    if not issues and actual_sql:
        statuses.append(Status.PASS)
    return issues, statuses


def check_artifact_integrity(
    ws_root: str | Path,
    manifest: ManifestLoadResult | Mapping[str, Any] | Path | str | None,
    deliverables_dir: str | Path | None = None,
    profile: str = "draft",
    *,
    sql_dist_dir: str | Path | None = "sql/dist",
) -> IntegrityReport:
    """Independently verify manifest validity, deliverable files, M==D equality, ZIP health, SHA-256, and provenance."""
    prof = profile.strip().lower() if isinstance(profile, str) else "draft"
    root = Path(ws_root).expanduser().resolve()

    data, manifest_issue = _resolve_manifest_input(manifest)
    if manifest_issue is not None or data is None:
        issue = manifest_issue or IntegrityIssue(
            status=Status.CORRUPT,
            code="MANIFEST-CORRUPT",
            path="build_manifest.json",
            message="Manifest data is unavailable",
        )
        return IntegrityReport(status=issue.status, profile=prof, checked_count=0, issues=[issue])

    issues: list[IntegrityIssue] = []
    statuses: list[Status] = []
    checked_count = 0

    entries = _collect_entries(data)
    for entry in entries:
        rel_path = str(entry["path"])
        checked_count += 1

        try:
            fp = ensure_within_workspace(rel_path, root, allow_root=False)
        except WorkspaceSecurityError as exc:
            issue = IntegrityIssue(Status.CORRUPT, "ARTIFACT-PATH-ESCAPE", rel_path, str(exc))
            issues.append(issue)
            statuses.append(issue.status)
            continue

        if not fp.exists() or not fp.is_file():
            issue = IntegrityIssue(Status.MISSING, "ARTIFACT-MISSING", rel_path, "Recorded artifact does not exist")
            issues.append(issue)
            statuses.append(issue.status)
            continue

        actual_size = fp.stat().st_size
        if actual_size == 0:
            issue = IntegrityIssue(Status.CORRUPT, "ARTIFACT-EMPTY", rel_path, "Artifact file is 0 bytes")
            issues.append(issue)
            statuses.append(issue.status)
            continue

        if fp.suffix.lower() in ZIP_CHECK_SUFFIXES:
            zip_err = verify_zip_integrity(fp)
            if zip_err is not None:
                issue = IntegrityIssue(Status.CORRUPT, "ARTIFACT-BAD-ZIP", rel_path, zip_err)
                issues.append(issue)
                statuses.append(issue.status)
                continue
            if fp.suffix.lower() == ".xlsx":
                xlsx_err = verify_xlsx_content_integrity(fp)
                if xlsx_err is not None:
                    issue = IntegrityIssue(Status.CORRUPT, "ARTIFACT-BAD-XLSX", rel_path, xlsx_err)
                    issues.append(issue)
                    statuses.append(issue.status)
                    continue

        expected_sha = entry.get("sha256")
        if isinstance(expected_sha, str) and expected_sha.strip():
            actual_sha = sha256_file(fp)
            if actual_sha.lower() != expected_sha.strip().lower():
                issue = IntegrityIssue(
                    Status.MODIFIED,
                    "ARTIFACT-SHA256-MISMATCH",
                    rel_path,
                    f"SHA-256 mismatch (expected {expected_sha[:12]}..., got {actual_sha[:12]}...)",
                )
                issues.append(issue)
                statuses.append(issue.status)
                continue

        expected_size = entry.get("size")
        if isinstance(expected_size, int) and not isinstance(expected_size, bool) and actual_size != expected_size:
            issue = IntegrityIssue(
                Status.MODIFIED,
                "ARTIFACT-SIZE-MISMATCH",
                rel_path,
                f"File size mismatch (expected {expected_size} bytes, got {actual_size} bytes)",
            )
            issues.append(issue)
            statuses.append(issue.status)
            continue

        # Provenance staleness check: generated artifact whose input source was deleted or modified.
        producer = entry.get("producer")
        inputs = entry.get("inputs")
        origin = str(entry.get("origin") or "generated").strip().lower()
        input_hashes = entry.get("input_hashes") if isinstance(entry.get("input_hashes"), Mapping) else {}
        if producer and isinstance(inputs, list) and inputs and origin != "imported":
            stale_found = False
            for inp in inputs:
                inp_rel = normalize_rel_path(str(inp))
                try:
                    inp_fp = ensure_within_workspace(inp_rel, root, allow_root=False)
                except WorkspaceSecurityError as exc:
                    issue = IntegrityIssue(Status.STALE, "ARTIFACT-INPUT-INVALID", rel_path, f"Input '{inp_rel}' invalid: {exc}")
                    issues.append(issue)
                    statuses.append(issue.status)
                    stale_found = True
                    continue
                if not inp_fp.exists() or not inp_fp.is_file():
                    issue = IntegrityIssue(
                        Status.STALE,
                        "ARTIFACT-INPUT-MISSING",
                        rel_path,
                        f"Source input '{inp_rel}' for producer '{producer}' has been deleted",
                    )
                    issues.append(issue)
                    statuses.append(issue.status)
                    stale_found = True
                    continue
                exp_inp_sha = input_hashes.get(inp_rel) or input_hashes.get(str(inp))
                if isinstance(exp_inp_sha, str) and exp_inp_sha.strip():
                    act_inp_sha = sha256_file(inp_fp)
                    if act_inp_sha.lower() != exp_inp_sha.strip().lower():
                        issue = IntegrityIssue(
                            Status.STALE,
                            "ARTIFACT-INPUT-CHANGED",
                            rel_path,
                            f"Source input '{inp_rel}' changed since '{rel_path}' was generated",
                        )
                        issues.append(issue)
                        statuses.append(issue.status)
                        stale_found = True
            if stale_found:
                continue

        statuses.append(Status.PASS)

    # Exact set equality M == D on managed deliverables directory (T38)
    if deliverables_dir is not None:
        try:
            deliv_exact_path = ensure_within_workspace(deliverables_dir, root, allow_root=False)
        except WorkspaceSecurityError as exc:
            issue = IntegrityIssue(Status.INCOMPLETE, "DELIVERABLES-PATH-INVALID", str(deliverables_dir), str(exc))
            issues.append(issue)
            statuses.append(issue.status)
        else:
            if deliv_exact_path.is_dir():
                deliv_rel_prefix = deliv_exact_path.resolve().relative_to(root).as_posix().rstrip("/") + "/"
                manifest_deliv_set = {
                    str(e["path"])
                    for e in entries
                    if str(e["path"]).startswith(deliv_rel_prefix)
                }
                disk_deliv_set: set[str] = set()
                for fp in sorted(deliv_exact_path.rglob("*")):
                    if (fp.is_file() or fp.is_symlink()) and fp.name not in _IGNORED_FILES:
                        disk_deliv_set.add(fp.relative_to(root).as_posix())

                already_missing = {i.path for i in issues if i.code == "ARTIFACT-MISSING"}
                for miss in sorted(manifest_deliv_set - disk_deliv_set):
                    if miss not in already_missing:
                        issue = IntegrityIssue(
                            Status.MISSING,
                            "ARTIFACT-MISSING",
                            miss,
                            "Recorded deliverable is missing from deliverables directory",
                        )
                        issues.append(issue)
                        statuses.append(issue.status)
                for extra in sorted(disk_deliv_set - manifest_deliv_set):
                    issue = IntegrityIssue(
                        Status.MODIFIED,
                        "DELIVERABLE-UNREGISTERED",
                        extra,
                        "Unregistered file found in managed deliverables directory (not in build_manifest.json)",
                    )
                    issues.append(issue)
                    statuses.append(issue.status)

    # Check sql/dist/ against sql_manifest.json for unregistered .sql files (T37)
    if sql_dist_dir is not None:
        sql_issues, sql_statuses = _check_sql_dist_unregistered(root, sql_dist_dir)
        issues.extend(sql_issues)
        statuses.extend(sql_statuses)

    # Release profile: verify all required deliverable subdirectories exist and contain files.
    if prof == "release":
        deliv_arg = deliverables_dir if deliverables_dir is not None else data.get("deliverables_dir", "交付成品")
        try:
            deliv_path = ensure_within_workspace(deliv_arg, root, allow_root=False)
        except WorkspaceSecurityError as exc:
            issue = IntegrityIssue(Status.INCOMPLETE, "DELIVERABLES-PATH-INVALID", str(deliv_arg), str(exc))
            issues.append(issue)
            statuses.append(issue.status)
        else:
            if not deliv_path.is_dir():
                issue = IntegrityIssue(
                    Status.INCOMPLETE,
                    "DELIVERABLES-DIR-MISSING",
                    str(deliv_arg),
                    "Deliverables directory does not exist",
                )
                issues.append(issue)
                statuses.append(issue.status)
            else:
                for sub_name in REQUIRED_RELEASE_SUBDIRS:
                    sub_dir = deliv_path / sub_name
                    rel_sub = f"{normalize_rel_path(str(deliv_arg)).rstrip('/')}/{sub_name}"
                    if not sub_dir.is_dir():
                        issue = IntegrityIssue(
                            Status.INCOMPLETE,
                            "DELIVERABLES-SUBDIR-MISSING",
                            rel_sub,
                            f"Required release subdirectory '{sub_name}' is missing",
                        )
                        issues.append(issue)
                        statuses.append(issue.status)
                    elif not _dir_has_real_file(sub_dir):
                        issue = IntegrityIssue(
                            Status.INCOMPLETE,
                            "DELIVERABLES-SUBDIR-EMPTY",
                            rel_sub,
                            f"Required release subdirectory '{sub_name}' is empty",
                        )
                        issues.append(issue)
                        statuses.append(issue.status)
                    else:
                        statuses.append(Status.PASS)

    final_status = aggregate_status(statuses) if statuses else Status.SKIPPED
    return IntegrityReport(status=final_status, profile=prof, checked_count=checked_count, issues=issues)
