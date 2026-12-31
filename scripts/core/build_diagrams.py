"""Diagram/table builders, asset synchronization, and write-ahead atomic diagram commits."""

from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
import zipfile
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from .build_common import (
    BUILD_MANIFEST_NAME,
    EDRAW_SCRIPT,
    RENDER_SCRIPT,
    _check_write_conflicts,
    _cleanup_orphans_for_stage,
    _finalize_managed_marker_for_cleanup,
    _freeze_produced_hashes,
    _load_prev_manifest_strict,
    _load_prev_stage_manifest_strict,
    diff_emitted,
    find_typst_bin,
    inspect_dd_file,
    inspect_relations_file,
    is_bundle_spec,
    load_json_strict_file,
    make_pending_stage_entry,
    natural_key,
    pick_er_file,
    run_cmd,
    snapshot_files,
    stage_result,
    trim_output,
    write_json,
)
from .course_config import load_course_config
from .io_utils import write_text_utf8
from .lifecycle import assess_write, discover_diagram_specs
from .manifest import (
    STAGE_MANIFEST_FILENAME,
    ManifestLoadResult,
    load_manifest_strict,
    promote_pending_stage_artifacts,
    record_pending_stage_artifacts,
    sha256_file,
)
from .status import Status
from .workspace import (
    ensure_within_workspace,
    make_staging_dir,
    new_build_id,
    normalize_rel_path,
    safe_rmtree,
    write_managed_marker,
)

_DFD_BOUNDARY_RE = re.compile(r"^P(\d+)(?:\.(\d+))?$", re.IGNORECASE)


def dfd_page_level(data: dict[str, Any]) -> int:
    boundary = data.get("boundary")
    if isinstance(boundary, dict):
        b_id = str(boundary.get("id") or "").strip()
        if b_id.upper() == "P0":
            return 1
        m = _DFD_BOUNDARY_RE.match(b_id)
        if m:
            return 2 + (1 if m.group(2) else 0)
    page_name = str(data.get("page_name") or "")
    if "第一层" in page_name or "0层" in page_name:
        return 0
    if "第二层" in page_name or "1层" in page_name:
        return 1
    if "第三层" in page_name or "2层" in page_name:
        return 2
    procs = data.get("processes")
    if isinstance(procs, list):
        proc_ids = [str(p.get("id") or "").strip().upper() for p in procs if isinstance(p, dict)]
        if proc_ids == ["P0"]:
            return 0
    return 1 if boundary else 0


def detect_dfd_levels_from_specs(ws_dir: Path, paths: dict[str, str]) -> list[int]:
    dfd_specs = discover_diagram_specs(ws_dir, paths).dfd
    pages: list[dict[str, Any]] = []
    for f in dfd_specs.active_files:
        res = load_json_strict_file(f)
        if res.status != "READY" or not isinstance(res.data, dict):
            continue
        if is_bundle_spec(f, res.data):
            for pg in res.data.get("pages") or []:
                if isinstance(pg, dict):
                    pages.append(pg)
        else:
            pages.append(res.data)
    if not pages:
        return []
    return sorted({dfd_page_level(pg) for pg in pages})


def dfd_levels_complete(levels: Iterable[int], required_levels: int | None = None) -> bool:
    req = required_levels if required_levels is not None else load_course_config().dfd_levels
    lv_set = set(levels)
    if req <= 1:
        return 0 in lv_set
    if req == 2:
        return 0 in lv_set and 1 in lv_set
    return all(lv in lv_set for lv in range(req - 1)) and any(lv >= req - 1 for lv in lv_set)


def dfd_deliverable_filename(levels: list[int], required_levels: int | None = None) -> str:
    req = required_levels if required_levels is not None else load_course_config().dfd_levels
    if dfd_levels_complete(levels, required_levels=req):
        return "三层数据流程图.edx" if req == 3 else f"{req}层数据流程图.edx"
    if levels == [0]:
        return "数据流程图_仅顶层草稿.edx"
    return "数据流程图_草稿.edx"


def dfd_sort_key(path: Path, data: dict[str, Any]) -> tuple[int, int, int, list[int | str]]:
    page_name = str(data.get("page_name") or "")
    boundary = data.get("boundary")
    b_id = str(boundary.get("id") or "").strip() if isinstance(boundary, dict) else ""
    if b_id:
        if b_id.upper() == "P0":
            return (1, 0, 0, natural_key(path.stem))
        m = _DFD_BOUNDARY_RE.match(b_id)
        if m:
            return (2, int(m.group(1)), int(m.group(2) or 0), natural_key(path.stem))
    if "第一层" in page_name or "0层" in page_name:
        return (0, 0, 0, natural_key(path.stem))
    if "第二层" in page_name or "1层" in page_name:
        return (1, 0, 0, natural_key(path.stem))
    if "第三层" in page_name or "2层" in page_name:
        return (2, 999, 0, natural_key(path.stem))
    stem_low = path.stem.lower()
    if re.search(r"(^|_)l0($|_)", stem_low) or "context" in stem_low:
        return (0, 0, 0, natural_key(path.stem))
    if re.search(r"(^|_)l1($|_)", stem_low):
        return (1, 0, 0, natural_key(path.stem))
    if re.search(r"(^|_)l2($|_)", stem_low):
        return (2, 999, 0, natural_key(path.stem))
    if not boundary:
        return (0, 0, 0, natural_key(path.stem))
    return (2, 999, 0, natural_key(path.stem))


def discover_diagram_asset_mappings(
    ws_dir: Path,
    paths: dict[str, str],
    assets_dir: Path,
    ext: str,
) -> list[tuple[Path, Path]]:
    if not assets_dir.is_dir():
        return []
    diag_root = ws_dir.resolve() / paths["diagrams_dir"]
    by_stem: dict[str, Path] = {}
    by_mode: dict[str, list[Path]] = {"tfd": [], "dfd": [], "er": []}
    for mode in ("tfd", "dfd", "er"):
        mdir = diag_root / mode
        if not mdir.is_dir():
            continue
        for p in sorted(mdir.glob("*.svg")):
            if p.is_file():
                by_stem[p.stem] = p
                by_mode[mode].append(p)
    if not by_stem:
        return []

    mappings: list[tuple[Path, Path]] = []
    for asset_file in sorted(assets_dir.glob(f"*{ext}")):
        if not asset_file.is_file():
            continue
        stem = asset_file.stem
        if stem in by_stem:
            mappings.append((by_stem[stem], asset_file))
            continue
        mode_hint = stem.split("_", 1)[0].lower()
        pool = by_mode.get(mode_hint) if mode_hint in by_mode and by_mode[mode_hint] else list(by_stem.values())
        cands = [p for p in pool if p.stem.startswith(stem + "_")]
        if len(cands) == 1:
            mappings.append((cands[0], asset_file))
    return mappings


def discover_asset_svg_mappings(ws_dir: Path, paths: dict[str, str]) -> list[tuple[Path, Path]]:
    ws_root = ws_dir.resolve()
    return discover_diagram_asset_mappings(ws_root, paths, (ws_root / paths["report_dir"]) / "assets", ".svg")


def discover_ppt_asset_png_mappings(ws_dir: Path, paths: dict[str, str]) -> list[tuple[Path, Path]]:
    ws_root = ws_dir.resolve()
    return discover_diagram_asset_mappings(ws_root, paths, (ws_root / paths["ppt_dir"]) / "assets", ".png")


def load_recorded_ppt_src_hashes(ws_root: Path) -> dict[str, str]:
    bm_res = load_manifest_strict(ws_root / BUILD_MANIFEST_NAME)
    if bm_res.status is not Status.PASS or not isinstance(bm_res.data, dict):
        return {}
    out: dict[str, str] = {}
    dist_files = bm_res.data.get("dist_files")
    if isinstance(dist_files, list):
        for item in dist_files:
            if isinstance(item, dict) and item.get("path") and item.get("source_svg_sha256"):
                out[str(item["path"])] = str(item["source_svg_sha256"])
    return out


def is_ppt_png_stale(
    src_svg: Path,
    dst_png: Path,
    dst_rel: str,
    recorded_src_hashes: Mapping[str, str],
) -> bool:
    if not dst_png.is_file():
        return True
    if dst_png.stat().st_mtime_ns < src_svg.stat().st_mtime_ns:
        return True
    rec_hash = recorded_src_hashes.get(dst_rel)
    if rec_hash and rec_hash != sha256_file(src_svg):
        return True
    return False


def _has_svg_rasterizer() -> bool:
    return bool(shutil.which("rsvg-convert")) or (bool(find_typst_bin()) and bool(shutil.which("pdftoppm")))


def _write_deterministic_zip(src_file: Path, arcname: str, dst_zip: Path) -> None:
    dst_zip.parent.mkdir(parents=True, exist_ok=True)
    zi = zipfile.ZipInfo(filename=arcname, date_time=(2026, 1, 1, 0, 0, 0))
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.external_attr = 0o644 << 16
    with zipfile.ZipFile(dst_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(zi, src_file.read_bytes())


def rasterize_svg_to_png(src_svg: Path, dst_png: Path, *, dpi: int = 180) -> tuple[bool, str]:
    dst_png.parent.mkdir(parents=True, exist_ok=True)
    rsvg_bin = shutil.which("rsvg-convert")
    if rsvg_bin:
        proc = run_cmd([rsvg_bin, "-f", "png", "-d", str(dpi), "-p", str(dpi), "-o", str(dst_png), str(src_svg)])
        if proc.returncode == 0 and dst_png.is_file():
            return True, "rsvg-convert"
        return False, f"rsvg-convert failed: {trim_output(proc.stderr or proc.stdout, max_lines=4)}"

    typst_bin = find_typst_bin()
    pdftoppm_bin = shutil.which("pdftoppm")
    if typst_bin and pdftoppm_bin:
        with tempfile.TemporaryDirectory(prefix="nwafu_svg2png_") as tmp:
            tmp_dir = Path(tmp)
            tmp_svg = tmp_dir / "diagram.svg"
            tmp_typ = tmp_dir / "diagram.typ"
            tmp_pdf = tmp_dir / "diagram.pdf"
            out_prefix = tmp_dir / "diagram_out"
            shutil.copyfile(src_svg, tmp_svg)
            write_text_utf8(
                tmp_typ,
                '#set page(width: auto, height: auto, margin: 0pt, fill: white)\n#image("diagram.svg")\n',
            )
            r1 = run_cmd([typst_bin, "compile", "--root", str(tmp_dir), str(tmp_typ), str(tmp_pdf)])
            if r1.returncode != 0 or not tmp_pdf.is_file():
                return False, f"typst failed: {trim_output(r1.stderr or r1.stdout, max_lines=4)}"
            r2 = run_cmd([pdftoppm_bin, "-png", "-r", str(dpi), "-singlefile", str(tmp_pdf), str(out_prefix)])
            gen_png = Path(f"{out_prefix}.png")
            if r2.returncode != 0 or not gen_png.is_file():
                return False, f"pdftoppm failed: {trim_output(r2.stderr or r2.stdout, max_lines=4)}"
            shutil.copyfile(gen_png, dst_png)
            return True, "typst+pdftoppm"

    return False, "No SVG rasterizer found (install rsvg-convert, or typst + pdftoppm)"


def sync_ppt_assets(
    ws_dir: Path,
    paths: dict[str, str],
    *,
    prev_manifest: ManifestLoadResult | None = None,
    stage_manifest: ManifestLoadResult | None = None,
) -> tuple[list[str], list[str], list[str], dict[str, str], list[str]]:
    ws_root = ws_dir.resolve()
    prev_res = prev_manifest if prev_manifest is not None else _load_prev_manifest_strict(ws_root)
    sm_res = stage_manifest if stage_manifest is not None else _load_prev_stage_manifest_strict(ws_root)
    recorded = load_recorded_ppt_src_hashes(ws_root)
    all_mapped: list[str] = []
    updated: list[str] = []
    errors: list[str] = []
    conflicts: list[str] = []
    src_map: dict[str, str] = {}
    mappings = discover_ppt_asset_png_mappings(ws_root, paths)
    stale_targets: list[tuple[Path, Path, str]] = []
    for src_svg, dst_png in mappings:
        rel = normalize_rel_path(dst_png.resolve().relative_to(ws_root).as_posix())
        src_rel = normalize_rel_path(src_svg.resolve().relative_to(ws_root).as_posix())
        all_mapped.append(rel)
        src_map[rel] = src_rel
        if is_ppt_png_stale(src_svg, dst_png, rel, recorded):
            dec = assess_write(ws_root, rel, prev_res, stage_manifest=sm_res)
            if not dec.allowed:
                conflicts.append(dec.message)
            else:
                stale_targets.append((src_svg, dst_png, rel))
    if conflicts:
        return sorted(dict.fromkeys(all_mapped)), [], errors, src_map, conflicts
    for src_svg, dst_png, rel in stale_targets:
        ok, info = rasterize_svg_to_png(src_svg, dst_png)
        if ok:
            updated.append(rel)
        else:
            errors.append(f"{rel}: {info}")
    return sorted(dict.fromkeys(all_mapped)), sorted(dict.fromkeys(updated)), errors, src_map, conflicts


def sync_report_assets(
    ws_dir: Path,
    paths: dict[str, str],
    *,
    prev_manifest: ManifestLoadResult | None = None,
    stage_manifest: ManifestLoadResult | None = None,
) -> tuple[list[str], list[str], dict[str, str], list[str]]:
    ws_root = ws_dir.resolve()
    prev_res = prev_manifest if prev_manifest is not None else _load_prev_manifest_strict(ws_root)
    sm_res = stage_manifest if stage_manifest is not None else _load_prev_stage_manifest_strict(ws_root)
    all_mapped: list[str] = []
    updated: list[str] = []
    conflicts: list[str] = []
    src_map: dict[str, str] = {}
    stale_targets: list[tuple[Path, Path, str]] = []
    for src, dst in discover_asset_svg_mappings(ws_root, paths):
        rel = normalize_rel_path(dst.resolve().relative_to(ws_root).as_posix())
        src_rel = normalize_rel_path(src.resolve().relative_to(ws_root).as_posix())
        all_mapped.append(rel)
        src_map[rel] = src_rel
        if sha256_file(src) != sha256_file(dst):
            dec = assess_write(ws_root, rel, prev_res, stage_manifest=sm_res)
            if not dec.allowed:
                conflicts.append(dec.message)
            else:
                stale_targets.append((src, dst, rel))
    if conflicts:
        return sorted(dict.fromkeys(all_mapped)), [], src_map, conflicts
    for src, dst, rel in stale_targets:
        shutil.copy2(src, dst)
        updated.append(rel)
    return sorted(dict.fromkeys(all_mapped)), sorted(dict.fromkeys(updated)), src_map, conflicts


def _clean_mode_orphans(
    ws_root: Path,
    paths: dict[str, str],
    mode: str,
    mode_out: Path,
    *,
    stage_manifest: ManifestLoadResult | None = None,
    exclude_rels: set[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Remove only P0-01 verified orphaned generated diagram outputs inside ``diagrams/<mode>/``."""
    _ = mode_out
    mode_rel = Path(paths["diagrams_dir"]).as_posix().rstrip("/") + "/" + mode

    def _deleted_diagram_inputs(_rel: str, entry: Mapping[str, Any]) -> list[str] | None:
        raw_inputs = entry.get("inputs")
        if not isinstance(raw_inputs, list) or not raw_inputs:
            return None
        norm = [normalize_rel_path(i) for i in raw_inputs if str(i).strip()]
        deleted = [inp for inp in norm if not (ws_root / inp).exists()]
        return deleted if deleted else None

    cleaned, conflicts, _ = _cleanup_orphans_for_stage(
        ws_root,
        paths,
        stage_name="diagrams",
        allowed_roots=[mode_rel],
        candidate_filter=lambda rel, _e: (
            rel.lower().endswith((".edx", ".svg", ".md"))
            and (exclude_rels is None or rel not in exclude_rels)
        ),
        primary_inputs_fn=_deleted_diagram_inputs,
        stage_manifest=stage_manifest,
    )
    return cleaned, conflicts


def build_diagrams(
    ws_dir: Path,
    paths: dict[str, str],
    strict: bool,
    *,
    stage_manifest: ManifestLoadResult | None = None,
) -> dict[str, Any]:
    if not EDRAW_SCRIPT.is_file():
        return stage_result("diagrams", Status.SKIPPED, f"Tool missing: {EDRAW_SCRIPT.name}")

    ws_root = ws_dir.resolve()
    prev_res = _load_prev_manifest_strict(ws_root)
    sm_res = stage_manifest if stage_manifest is not None else _load_prev_stage_manifest_strict(ws_root)
    if sm_res.status is Status.CORRUPT:
        return stage_result(
            "diagrams",
            Status.CORRUPT,
            f"Corrupt {STAGE_MANIFEST_FILENAME}: {sm_res.reason}",
            output=sm_res.reason,
        )
    diag_specs = discover_diagram_specs(ws_root, paths)
    out_root = ws_root / paths["diagrams_dir"]
    diagrams_rel_root = normalize_rel_path(paths["diagrams_dir"]).rstrip("/")
    emitted: list[str] = []
    produced_hashes: dict[str, str] = {}
    provenance: dict[str, dict[str, Any]] = {}
    cleaned_all: list[str] = []
    conflicts_all: list[str] = []
    errors: list[str] = []
    per_mode: dict[str, int] = {"tfd": 0, "dfd": 0, "er": 0}
    bundled_notes: list[str] = []
    fresh_mode_edx: dict[str, list[str]] = {"tfd": [], "dfd": [], "er": []}
    dfd_levels: list[int] = []
    total_units = 0

    # P1-04: fail early without touching diagrams/ if any mode directory has invalid JSON files.
    invalid_dir_errors: list[str] = []
    for mode in ("tfd", "dfd", "er"):
        ms = diag_specs.by_mode(mode)
        for bad_file in ms.invalid_dir_files:
            total_units += 1
            res = load_json_strict_file(bad_file)
            msg = res.format_error() if res.status != "READY" else f"{bad_file.name}: non-object JSON spec"
            invalid_dir_errors.append(f"[{mode}] {msg}")
    if invalid_dir_errors:
        return stage_result(
            "diagrams",
            Status.FAIL,
            f"{len(invalid_dir_errors)}/{total_units} target(s) failed (none ok)",
            details={
                "emitted": [],
                "produced_hashes": {},
                "provenance": {},
                "counts": per_mode,
                "fresh_edx": fresh_mode_edx,
                "dfd_levels": dfd_levels,
            },
            output="\n".join(invalid_dir_errors),
        )

    # P0-01: pre-check ALL planned diagram output targets before rendering, writing, or deleting anything.
    planned_targets: list[str] = []
    for mode in ("tfd", "dfd", "er"):
        ms = diag_specs.by_mode(mode)
        mode_rel_prefix = f"{diagrams_rel_root}/{mode}"
        single_pre: list[Path] = []
        for sf in ms.dir_singles:
            res = load_json_strict_file(sf)
            if res.status == "READY" and isinstance(res.data, dict):
                single_pre.append(sf)
        if mode in ("dfd", "tfd"):
            if len(single_pre) >= 2:
                planned_targets.append(f"{mode_rel_prefix}/{mode}_all_tabs.edx")
                for sf in single_pre:
                    planned_targets.append(f"{mode_rel_prefix}/{sf.stem}.svg")
            elif len(single_pre) == 1:
                sf = single_pre[0]
                planned_targets.append(f"{mode_rel_prefix}/{sf.stem}.edx")
                planned_targets.append(f"{mode_rel_prefix}/{sf.stem}.svg")
            else:
                explicit_pre = list(ms.dir_bundles)
                if not explicit_pre and ms.external_bundle is not None:
                    bres = load_json_strict_file(ms.external_bundle)
                    if bres.status == "READY" and isinstance(bres.data, dict) and is_bundle_spec(ms.external_bundle, bres.data):
                        explicit_pre.append(ms.external_bundle)
                for bf in explicit_pre:
                    planned_targets.append(f"{mode_rel_prefix}/{bf.stem}.edx")
                    planned_targets.append(f"{mode_rel_prefix}/{bf.stem}.svg")
                    bres = load_json_strict_file(bf)
                    if bres.status == "READY" and isinstance(bres.data, dict) and isinstance(bres.data.get("pages"), list):
                        for idx in range(1, len(bres.data["pages"]) + 1):
                            planned_targets.append(f"{mode_rel_prefix}/{bf.stem}_p{idx}.svg")
        else:
            has_er_attrs_pre = False
            can_raster = _has_svg_rasterizer()
            for sf in ms.active_files:
                planned_targets.append(f"{mode_rel_prefix}/{sf.stem}.edx")
                planned_targets.append(f"{mode_rel_prefix}/{sf.stem}.svg")
                if can_raster:
                    planned_targets.append(f"{mode_rel_prefix}/{sf.stem}.png")
                bres = load_json_strict_file(sf)
                if bres.status == "READY" and isinstance(bres.data, dict):
                    if isinstance(bres.data.get("pages"), list):
                        for idx in range(1, len(bres.data["pages"]) + 1):
                            planned_targets.append(f"{mode_rel_prefix}/{sf.stem}_p{idx}.svg")
                    if any(bool(e.get("attributes")) for e in (bres.data.get("entities") or []) if isinstance(e, dict)) or any(
                        bool(r.get("attributes")) for r in (bres.data.get("relationships") or []) if isinstance(r, dict)
                    ):
                        has_er_attrs_pre = True
            if len(single_pre) >= 2:
                planned_targets.append(f"{mode_rel_prefix}/er_all_tabs.edx")
                planned_targets.append(f"{mode_rel_prefix}/er_all_tabs.zip")
                if has_er_attrs_pre:
                    planned_targets.append(f"{mode_rel_prefix}/er_attributes.md")

    write_conflicts = _check_write_conflicts(ws_root, planned_targets, prev_res, stage_manifest=sm_res)
    if write_conflicts:
        return stage_result(
            "diagrams",
            Status.CONFLICT,
            f"Refused to overwrite {len(write_conflicts)} protected diagram file(s)",
            details={"conflicts": write_conflicts},
            output="\n".join(write_conflicts),
        )

    def _run_edraw(mode: str, spec_path: Path, out_edx: Path, out_svg: Path) -> Any:
        cmd = [
            sys.executable,
            str(EDRAW_SCRIPT),
            "--mode",
            mode,
            "--spec",
            str(spec_path),
            "--out-edx",
            str(out_edx),
            "--out-svg",
            str(out_svg),
        ]
        if strict:
            cmd.append("--strict")
        return run_cmd(cmd)

    def _make_prov(inputs: list[str]) -> dict[str, Any]:
        return {
            "producer": "generate_edraw.py",
            "inputs": list(inputs),
            "origin": "generated",
        }

    # P1-04, P1-05, P1-07: Render ALL TFD/DFD/E-R targets inside an isolated workspace temp dir;
    # pre-write pending_stages -> os.replace -> promote pending_stages -> clean old orphans last.
    diag_stage_id = new_build_id("diag")
    stage_diag_dir = make_staging_dir(
        ws_root,
        prefix=".stage_diagrams_",
        build_id=diag_stage_id,
        ws_root=ws_root,
        meta={"role": "diagrams_staging", "build_id": diag_stage_id},
    )
    staged_outputs: list[tuple[Path, str, str, dict[str, Any]]] = []
    active_modes: list[str] = []

    try:
        for mode in ("tfd", "dfd", "er"):
            ms = diag_specs.by_mode(mode)
            stage_mode_out = stage_diag_dir / mode
            mode_rel_prefix = f"{diagrams_rel_root}/{mode}"

            single_specs: list[tuple[Path, dict[str, Any]]] = []
            for sf in ms.dir_singles:
                res = load_json_strict_file(sf)
                if res.status == "READY" and isinstance(res.data, dict):
                    single_specs.append((sf, res.data))

            if mode in ("dfd", "tfd"):
                if len(single_specs) >= 2:
                    total_units += 1
                    active_modes.append(mode)
                    if mode == "dfd":
                        ordered = sorted(single_specs, key=lambda item: dfd_sort_key(item[0], item[1]))
                        dfd_levels = sorted({dfd_page_level(d) for _, d in ordered})
                    else:
                        ordered = sorted(single_specs, key=lambda item: natural_key(item[0].stem))

                    stage_mode_out.mkdir(parents=True, exist_ok=True)
                    stage_edx = stage_mode_out / f"{mode}_all_tabs.edx"
                    bundle_payload = {"pages": [data for _, data in ordered]}
                    spec_rels = [sf.resolve().relative_to(ws_root).as_posix() for sf, _ in ordered]
                    with tempfile.TemporaryDirectory(prefix=f"nwafu_{mode}_bundle_") as tmp:
                        tmp_dir = Path(tmp)
                        tmp_bundle = tmp_dir / f"{mode}_all_tabs.json"
                        tmp_svg_base = tmp_dir / f"{mode}_all_tabs.svg"
                        write_json(tmp_bundle, bundle_payload)
                        proc = _run_edraw(mode, tmp_bundle, stage_edx, tmp_svg_base)
                        if proc.returncode != 0:
                            err_msg = trim_output(proc.stderr or proc.stdout, max_lines=6)
                            errors.append(f"[{mode}] {stage_edx.name}: {err_msg or f'exit {proc.returncode}'}")
                        else:
                            per_mode[mode] += len(ordered)
                            bundled_notes.append(f"{mode.upper()}={len(ordered)}p->1edx")
                            rel_edx = normalize_rel_path(f"{mode_rel_prefix}/{mode}_all_tabs.edx")
                            staged_outputs.append((stage_edx, mode, rel_edx, _make_prov(spec_rels)))
                            for idx, (spec_file, _) in enumerate(ordered, start=1):
                                gen_svg = tmp_dir / f"{mode}_all_tabs_p{idx}.svg"
                                if gen_svg.is_file():
                                    stage_svg = stage_mode_out / f"{spec_file.stem}.svg"
                                    shutil.copyfile(gen_svg, stage_svg)
                                    rel_svg = normalize_rel_path(f"{mode_rel_prefix}/{spec_file.stem}.svg")
                                    spec_rel = spec_file.resolve().relative_to(ws_root).as_posix()
                                    staged_outputs.append((stage_svg, mode, rel_svg, _make_prov([spec_rel])))
                    continue

                if len(single_specs) == 1:
                    spec_file, spec_data = single_specs[0]
                    total_units += 1
                    active_modes.append(mode)
                    if mode == "dfd":
                        dfd_levels = [dfd_page_level(spec_data)]
                    stage_mode_out.mkdir(parents=True, exist_ok=True)
                    before = snapshot_files(stage_mode_out)
                    stage_edx = stage_mode_out / f"{spec_file.stem}.edx"
                    stage_svg = stage_mode_out / f"{spec_file.stem}.svg"
                    proc = _run_edraw(mode, spec_file, stage_edx, stage_svg)
                    if proc.returncode != 0:
                        err_msg = trim_output(proc.stderr or proc.stdout, max_lines=6)
                        errors.append(f"[{mode}] {spec_file.name}: {err_msg or f'exit {proc.returncode}'}")
                    else:
                        per_mode[mode] += 1
                        after = snapshot_files(stage_mode_out)
                        spec_rel = spec_file.resolve().relative_to(ws_root).as_posix()
                        for rel_in_stage in diff_emitted(stage_mode_out, before, after):
                            dst_rel = normalize_rel_path(f"{mode_rel_prefix}/{rel_in_stage}")
                            staged_outputs.append((stage_mode_out / rel_in_stage, mode, dst_rel, _make_prov([spec_rel])))
                    continue

                explicit_bundles = list(ms.dir_bundles)
                if not explicit_bundles and ms.external_bundle is not None:
                    bres = load_json_strict_file(ms.external_bundle)
                    if bres.status != "READY" or not isinstance(bres.data, dict):
                        total_units += 1
                        errors.append(f"[{mode}] {bres.format_error() or ms.external_bundle.name + ': invalid bundle'}")
                        continue
                    if is_bundle_spec(ms.external_bundle, bres.data):
                        explicit_bundles.append(ms.external_bundle)
                    else:
                        total_units += 1
                        errors.append(f"[{mode}] {ms.external_bundle.name}: bundle JSON must contain a 'pages' list")
                        continue

                if explicit_bundles:
                    stage_mode_out.mkdir(parents=True, exist_ok=True)
                    active_modes.append(mode)

                for bundle_file in explicit_bundles:
                    total_units += 1
                    bres = load_json_strict_file(bundle_file)
                    if bres.status != "READY" or not isinstance(bres.data, dict):
                        errors.append(f"[{mode}] {bres.format_error() or bundle_file.name + ': invalid bundle'}")
                        continue
                    if mode == "dfd":
                        pages = [pg for pg in (bres.data.get("pages") or []) if isinstance(pg, dict)]
                        dfd_levels = sorted({dfd_page_level(pg) for pg in pages})
                    before = snapshot_files(stage_mode_out)
                    stage_edx = stage_mode_out / f"{bundle_file.stem}.edx"
                    stage_svg = stage_mode_out / f"{bundle_file.stem}.svg"
                    proc = _run_edraw(mode, bundle_file, stage_edx, stage_svg)
                    if proc.returncode != 0:
                        err_msg = trim_output(proc.stderr or proc.stdout, max_lines=6)
                        errors.append(f"[{mode}] {bundle_file.name}: {err_msg or f'exit {proc.returncode}'}")
                    else:
                        n_pages = len(bres.data["pages"]) if isinstance(bres.data.get("pages"), list) else 1
                        per_mode[mode] += n_pages
                        bundled_notes.append(f"{mode.upper()}={n_pages}p->1edx")
                        after = snapshot_files(stage_mode_out)
                        b_rel = bundle_file.resolve().relative_to(ws_root).as_posix()
                        for rel_in_stage in diff_emitted(stage_mode_out, before, after):
                            dst_rel = normalize_rel_path(f"{mode_rel_prefix}/{rel_in_stage}")
                            staged_outputs.append((stage_mode_out / rel_in_stage, mode, dst_rel, _make_prov([b_rel])))
                continue

            # ER mode (supports specs/er/*.json and external specs/er_bundle.json)
            # Emits per-spec standalone .edx/.svg AND (when >=2 single ER specs exist)
            # also emits a combined multi-tab er_all_tabs.edx + textbook P226-227 er_attributes.md.
            er_targets = list(ms.active_files)
            if er_targets:
                stage_mode_out.mkdir(parents=True, exist_ok=True)
                active_modes.append(mode)
            for spec_file in er_targets:
                total_units += 1
                before = snapshot_files(stage_mode_out)
                stage_edx = stage_mode_out / f"{spec_file.stem}.edx"
                stage_svg = stage_mode_out / f"{spec_file.stem}.svg"
                proc = _run_edraw(mode, spec_file, stage_edx, stage_svg)
                if proc.returncode != 0:
                    err_msg = trim_output(proc.stderr or proc.stdout, max_lines=6)
                    errors.append(f"[{mode}] {spec_file.name}: {err_msg or f'exit {proc.returncode}'}")
                else:
                    per_mode[mode] += 1
                    after = snapshot_files(stage_mode_out)
                    spec_rel = spec_file.resolve().relative_to(ws_root).as_posix()
                    for rel_in_stage in diff_emitted(stage_mode_out, before, after):
                        dst_rel = normalize_rel_path(f"{mode_rel_prefix}/{rel_in_stage}")
                        staged_outputs.append((stage_mode_out / rel_in_stage, mode, dst_rel, _make_prov([spec_rel])))
                    if stage_svg.is_file() and _has_svg_rasterizer():
                        stage_png = stage_mode_out / f"{spec_file.stem}.png"
                        ok_png, _ = rasterize_svg_to_png(stage_svg, stage_png, dpi=220)
                        if ok_png and stage_png.is_file():
                            png_rel = normalize_rel_path(f"{mode_rel_prefix}/{spec_file.stem}.png")
                            staged_outputs.append((stage_png, mode, png_rel, _make_prov([spec_rel])))

            if len(single_specs) >= 2 and not errors:
                def _er_tab_sort_key(item: tuple[Path, dict[str, Any]]) -> tuple[int, list[int | str]]:
                    sf, data = item
                    role = str(data.get("role") or "").strip().lower()
                    label = f"{data.get('page_name', '')} {data.get('title', '')}".lower()
                    is_global = (
                        role == "global"
                        or sf.stem.lower() == "er_global"
                        or "全局" in label
                        or "global" in label
                    )
                    return (1 if is_global else 0, natural_key(sf.stem))

                ordered_er = sorted(single_specs, key=_er_tab_sort_key)
                has_er_attrs = any(
                    any(bool(e.get("attributes")) for e in (d.get("entities") or []) if isinstance(e, dict))
                    or any(bool(r.get("attributes")) for r in (d.get("relationships") or []) if isinstance(r, dict))
                    for _, d in ordered_er
                )
                stage_er_all = stage_mode_out / "er_all_tabs.edx"
                stage_er_attrs = stage_mode_out / "er_attributes.md"
                er_bundle_payload = {"pages": [d for _, d in ordered_er]}
                er_spec_rels = [sf.resolve().relative_to(ws_root).as_posix() for sf, _ in ordered_er]
                with tempfile.TemporaryDirectory(prefix="nwafu_er_bundle_") as tmp:
                    tmp_bundle = Path(tmp) / "er_all_tabs.json"
                    write_json(tmp_bundle, er_bundle_payload)
                    cmd = [
                        sys.executable,
                        str(EDRAW_SCRIPT),
                        "--mode",
                        "er",
                        "--spec",
                        str(tmp_bundle),
                        "--out-edx",
                        str(stage_er_all),
                    ]
                    if has_er_attrs:
                        cmd.extend(["--out-attrs", str(stage_er_attrs)])
                    if strict:
                        cmd.append("--strict")
                    proc = run_cmd(cmd)
                    if proc.returncode != 0:
                        err_msg = trim_output(proc.stderr or proc.stdout, max_lines=6)
                        errors.append(f"[er] er_all_tabs.edx: {err_msg or f'exit {proc.returncode}'}")
                    else:
                        bundled_notes.append(f"ER={len(ordered_er)}p->1edx+zip+singles")
                        rel_all = normalize_rel_path(f"{mode_rel_prefix}/er_all_tabs.edx")
                        staged_outputs.append((stage_er_all, mode, rel_all, _make_prov(er_spec_rels)))
                        stage_er_zip = stage_mode_out / "er_all_tabs.zip"
                        _write_deterministic_zip(stage_er_all, "E-R图合集.edx", stage_er_zip)
                        rel_zip = normalize_rel_path(f"{mode_rel_prefix}/er_all_tabs.zip")
                        staged_outputs.append((stage_er_zip, mode, rel_zip, _make_prov(er_spec_rels)))
                        if has_er_attrs and stage_er_attrs.is_file() and stage_er_attrs.stat().st_size > 0:
                            rel_attrs = normalize_rel_path(f"{mode_rel_prefix}/er_attributes.md")
                            staged_outputs.append((stage_er_attrs, mode, rel_attrs, _make_prov(er_spec_rels)))

        if total_units == 0:
            for mode in ("tfd", "dfd", "er"):
                mode_out = out_root / mode
                if mode_out.is_dir():
                    cl, cf = _clean_mode_orphans(ws_root, paths, mode, mode_out, stage_manifest=sm_res)
                    cleaned_all.extend(cl)
                    conflicts_all.extend(cf)
            skip_details: dict[str, Any] = {}
            if cleaned_all:
                skip_details["cleaned"] = sorted(dict.fromkeys(cleaned_all))
            if conflicts_all:
                skip_details["preserved_conflicts"] = conflicts_all
            msg = "No TFD/DFD/ER JSON specs authored yet"
            if cleaned_all:
                msg += f"; cleaned {len(cleaned_all)} obsolete generated diagram(s)"
            return stage_result(
                "diagrams",
                Status.SKIPPED,
                msg,
                details=skip_details or None,
                output="\n".join(conflicts_all),
            )

        # Atomic abort: if ANY sub-target failed, discard staging dir without touching diagrams/.
        if errors:
            return stage_result(
                "diagrams",
                Status.FAIL,
                f"{len(errors)}/{total_units} target(s) failed (atomic rollback: diagrams/ untouched)",
                details={
                    "emitted": [],
                    "produced_hashes": {},
                    "provenance": {},
                    "counts": {"tfd": 0, "dfd": 0, "er": 0},
                    "fresh_edx": {"tfd": [], "dfd": [], "er": []},
                    "dfd_levels": [],
                },
                output="\n".join(errors),
            )

        # Final write-conflict gate across EVERY actual rendered target before touching diagrams/.
        actual_target_rels = [dst_rel for _, _, dst_rel, _ in staged_outputs]
        final_conflicts = _check_write_conflicts(ws_root, actual_target_rels, prev_res, stage_manifest=sm_res)
        if final_conflicts:
            return stage_result(
                "diagrams",
                Status.CONFLICT,
                f"Refused to overwrite {len(final_conflicts)} protected diagram file(s)",
                details={"conflicts": final_conflicts},
                output="\n".join(final_conflicts),
            )

        # P1-07: Freeze hashes and pre-write pending_stages["diagrams"] BEFORE any os.replace.
        staged_with_hashes: list[tuple[Path, str, str, dict[str, Any], str]] = []
        pending_entries: list[dict[str, Any]] = []
        for stage_fp, mode, dst_rel, prov in staged_outputs:
            frozen_sha = sha256_file(stage_fp)
            fsize = stage_fp.stat().st_size
            staged_with_hashes.append((stage_fp, mode, dst_rel, prov, frozen_sha))
            pending_entries.append(
                make_pending_stage_entry(
                    ws_root,
                    dst_rel,
                    stage="diagrams",
                    producer=str(prov.get("producer") or "generate_edraw.py"),
                    inputs=prov.get("inputs") or [],
                    sha256=frozen_sha,
                    size=fsize,
                    build_id=diag_stage_id,
                    origin=str(prov.get("origin") or "generated"),
                )
            )

        prev_sm_for_orphans = sm_res
        try:
            record_pending_stage_artifacts(ws_root, "diagrams", pending_entries, diag_stage_id)
        except (OSError, ValueError) as exc:
            return stage_result(
                "diagrams",
                Status.FAIL,
                f"Failed to record pending diagram stage manifest (diagrams/ untouched): {exc}",
                details={"reason": "PENDING_STAGE_MANIFEST_FAILED"},
                output=str(exc),
            )

        # Commit all verified staged outputs via os.replace, capturing OSError cleanly (P2-08 / T107).
        for mode in ("tfd", "dfd", "er"):
            if mode in active_modes:
                mode_out = out_root / mode
                try:
                    mode_out.mkdir(parents=True, exist_ok=True)
                    write_managed_marker(mode_out, f"diagrams-{mode}")
                except OSError as exc:
                    return stage_result(
                        "diagrams",
                        Status.FAIL,
                        f"Failed to prepare diagram directory '{diagrams_rel_root}/{mode}': {exc}",
                        details={"reason": "DIAGRAM_COMMIT_IO_ERROR", "errno": exc.errno},
                        output=str(exc),
                    )

        for stage_fp, mode, dst_rel, prov, frozen_sha in staged_with_hashes:
            try:
                dst_fp = ensure_within_workspace(dst_rel, ws_root, allow_root=False)
                dst_fp.parent.mkdir(parents=True, exist_ok=True)
                os.replace(stage_fp, dst_fp)
            except OSError as exc:
                return stage_result(
                    "diagrams",
                    Status.FAIL,
                    f"Failed to commit diagram output '{dst_rel}': {exc}",
                    details={
                        "reason": "DIAGRAM_COMMIT_IO_ERROR",
                        "failed_path": dst_rel,
                        "errno": exc.errno,
                    },
                    output=str(exc),
                )
            emitted.append(dst_rel)
            produced_hashes[dst_rel] = frozen_sha
            provenance[dst_rel] = prov
            if dst_rel.lower().endswith(".edx"):
                fresh_mode_edx[mode].append(dst_rel)

        # Promote pending_stages["diagrams"] -> stages["diagrams"] once ALL os.replace calls succeed.
        try:
            promote_pending_stage_artifacts(ws_root, "diagrams")
        except (OSError, ValueError) as exc:
            return stage_result(
                "diagrams",
                Status.FAIL,
                f"Failed to promote pending diagram stage manifest: {exc}",
                details={"reason": "STAGE_MANIFEST_PROMOTE_FAILED"},
                output=str(exc),
            )

        # Clean old orphan diagram outputs ONLY AFTER new outputs are committed and promoted.
        emitted_set = set(emitted)
        for mode in ("tfd", "dfd", "er"):
            mode_out = out_root / mode
            if mode_out.is_dir():
                cl, cf = _clean_mode_orphans(
                    ws_root,
                    paths,
                    mode,
                    mode_out,
                    stage_manifest=prev_sm_for_orphans,
                    exclude_rels=emitted_set,
                )
                cleaned_all.extend(cl)
                conflicts_all.extend(cf)
    finally:
        try:
            _finalize_managed_marker_for_cleanup(stage_diag_dir, role="diagrams_staging", build_id=diag_stage_id)
            safe_rmtree(stage_diag_dir, ws_root, preserve_unmanaged=True)
        except Exception:
            pass

    emitted = sorted(dict.fromkeys(emitted))
    counts_desc = ", ".join(f"{m.upper()}={c}" for m, c in per_mode.items() if c > 0)
    bundle_suffix = f" [multi-tab: {', '.join(bundled_notes)}]" if bundled_notes else ""
    details = {
        "emitted": emitted,
        "produced_hashes": produced_hashes,
        "provenance": provenance,
        "counts": per_mode,
        "fresh_edx": fresh_mode_edx,
        "dfd_levels": dfd_levels,
    }
    if cleaned_all:
        details["cleaned"] = sorted(dict.fromkeys(cleaned_all))
    if conflicts_all:
        details["preserved_conflicts"] = conflicts_all
    return stage_result(
        "diagrams",
        Status.PASS,
        f"Built {sum(per_mode.values())} page(s) ({counts_desc}){bundle_suffix} -> {len(emitted)} file(s)",
        details=details,
        output="\n".join(conflicts_all),
    )


def build_tables(
    ws_dir: Path,
    paths: dict[str, str],
    *,
    stage_manifest: ManifestLoadResult | None = None,
) -> dict[str, Any]:
    if not RENDER_SCRIPT.is_file():
        return stage_result("tables", Status.SKIPPED, f"Tool missing: {RENDER_SCRIPT.name}")

    ws_root = ws_dir.resolve()
    dd_path = ws_root / paths["dd_file"]
    rel_path = ws_root / paths["relations_file"]
    dd_state, dd_res = inspect_dd_file(dd_path)
    rel_state, rel_res = inspect_relations_file(rel_path)

    invalid_msgs: list[str] = []
    if dd_state in ("EMPTY", "INVALID"):
        invalid_msgs.append(dd_res.format_error())
    if rel_state in ("EMPTY", "INVALID"):
        invalid_msgs.append(rel_res.format_error())
    if invalid_msgs:
        return stage_result("tables", Status.FAIL, "Invalid JSON in dd.json/relations.json", output="\n".join(invalid_msgs))

    has_dd = dd_state == "READY"
    has_rel = rel_state == "READY"
    prev_res = _load_prev_manifest_strict(ws_root)
    sm_res = stage_manifest if stage_manifest is not None else _load_prev_stage_manifest_strict(ws_root)
    if sm_res.status is Status.CORRUPT:
        return stage_result(
            "tables",
            Status.CORRUPT,
            f"Corrupt {STAGE_MANIFEST_FILENAME}: {sm_res.reason}",
            output=sm_res.reason,
        )

    # P0-01: pre-check ALL planned table outputs before modifying or deleting anything.
    out_dir = ws_root / paths["tables_dir"]
    tables_rel_prefix = normalize_rel_path(paths["tables_dir"]).rstrip("/")
    planned_table_targets: list[str] = []
    if has_dd:
        planned_table_targets.extend(
            [
                f"{tables_rel_prefix}/dd_tables.md",
                f"{tables_rel_prefix}/dd_tables.typ",
                f"{tables_rel_prefix}/dd_tables.xlsx",
            ]
        )
    if has_rel:
        planned_table_targets.extend(
            [
                f"{tables_rel_prefix}/schema_tables.md",
                f"{tables_rel_prefix}/schema_tables.typ",
            ]
        )
    if planned_table_targets:
        tbl_conflicts = _check_write_conflicts(ws_root, planned_table_targets, prev_res, stage_manifest=sm_res)
        if tbl_conflicts:
            return stage_result(
                "tables",
                Status.CONFLICT,
                f"Refused to overwrite {len(tbl_conflicts)} protected table file(s)",
                details={"conflicts": tbl_conflicts},
                output="\n".join(tbl_conflicts),
            )

    cleaned, conflicts, _ = _cleanup_orphans_for_stage(
        ws_root,
        paths,
        stage_name="tables",
        allowed_roots=[paths["tables_dir"]],
        stage_manifest=sm_res,
    )

    if not has_dd and not has_rel:
        details_skip: dict[str, Any] = {}
        if cleaned:
            details_skip["cleaned"] = cleaned
        if conflicts:
            details_skip["preserved_conflicts"] = conflicts
        msg = "dd.json and relations.json are empty or missing"
        if cleaned:
            msg += f"; cleaned {len(cleaned)} obsolete generated table(s)"
        return stage_result(
            "tables",
            Status.SKIPPED,
            msg,
            details=details_skip or None,
            output="\n".join(conflicts),
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    before = snapshot_files(out_dir)

    fmt = "all" if has_dd else "both"
    cmd = [sys.executable, str(RENDER_SCRIPT), "--format", fmt, "--out-dir", str(out_dir)]
    dd_rel = dd_path.resolve().relative_to(ws_root).as_posix()
    rel_rel = rel_path.resolve().relative_to(ws_root).as_posix()
    er_rel: str | None = None
    if has_dd:
        cmd.extend(["--dd", str(dd_path)])
    if has_rel:
        cmd.extend(["--relations", str(rel_path)])
        er_file = pick_er_file(ws_root / paths["er_dir"], ws_root=ws_root)
        if er_file is not None:
            cmd.extend(["--er", str(er_file)])
            er_rel = er_file.resolve().relative_to(ws_root).as_posix()

    proc = run_cmd(cmd)
    if proc.returncode != 0:
        return stage_result(
            "tables",
            Status.FAIL,
            f"render_tables.py exited {proc.returncode}",
            output=trim_output(proc.stderr or proc.stdout),
        )
    after = snapshot_files(out_dir)
    emitted = diff_emitted(ws_root, before, after)
    provenance: dict[str, dict[str, Any]] = {}
    for rel_p in emitted:
        fname = Path(rel_p).name.lower()
        if fname.startswith("dd_tables."):
            p_inputs = [dd_rel] if has_dd else []
        elif fname.startswith("schema_tables."):
            p_inputs = [rel_rel] if has_rel else []
            if er_rel:
                p_inputs.append(er_rel)
        else:
            p_inputs = ([dd_rel] if has_dd else []) + ([rel_rel] if has_rel else [])
        provenance[rel_p] = {"producer": "render_tables.py", "inputs": p_inputs, "origin": "generated"}
    sources = [name for ok, name in ((has_dd, "dd.json"), (has_rel, "relations.json")) if ok]
    produced_hashes = _freeze_produced_hashes(ws_root, emitted)
    details: dict[str, Any] = {
        "format": fmt,
        "emitted": emitted,
        "produced_hashes": produced_hashes,
        "provenance": provenance,
        "has_dd": has_dd,
        "has_rel": has_rel,
    }
    if cleaned:
        details["cleaned"] = cleaned
    if conflicts:
        details["preserved_conflicts"] = conflicts
    return stage_result(
        "tables",
        Status.PASS,
        f"Rendered {' + '.join(sources)} (format={fmt}) -> {len(emitted)} fresh file(s) in {paths['tables_dir']}/",
        details=details,
        output="\n".join(conflicts),
    )
