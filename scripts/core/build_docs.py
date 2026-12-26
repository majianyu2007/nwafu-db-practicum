"""PPTX and Typst document builders with write-ahead staged PPTX commit."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .build_common import (
    PPT_BUILD_SCRIPT,
    _check_write_conflicts,
    _finalize_managed_marker_for_cleanup,
    _freeze_produced_hashes,
    _load_prev_manifest_strict,
    _load_prev_stage_manifest_strict,
    _stage_manifest_for_cleanup,
    diff_emitted,
    find_typst_bin,
    inspect_deck_file,
    list_top_typ_files,
    make_pending_stage_entry,
    run_cmd,
    snapshot_files,
    stage_result,
    trim_output,
)
from .build_diagrams import sync_ppt_assets, sync_report_assets
from .lifecycle import (
    assess_generated_removal,
    collect_manifest_entries,
    collect_stage_manifest_entries,
    extract_ppt_image_deps,
    extract_typst_deps,
    is_inside_deliverables,
    safe_remove_generated_for_stage,
)
from .manifest import (
    STAGE_MANIFEST_FILENAME,
    ManifestLoadResult,
    clear_pending_stage_artifacts,
    promote_pending_stage_artifacts,
    record_pending_stage_artifacts,
    sha256_file,
)
from .status import Status
from .workspace import make_staging_dir, new_build_id, normalize_rel_path, safe_rmtree


def _cleanup_stale_ppt_outputs(
    ws_root: Path,
    paths: dict[str, str],
    ppt_cfg: Mapping[str, Any],
    *,
    stage_manifest: ManifestLoadResult | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Safely remove previously tool-generated PPTX/PDF artifacts inside ``ppt/`` ONLY."""
    if str(ppt_cfg.get("origin") or "generated").strip().lower() == "imported":
        return [], [], []

    ppt_dir_rel = Path(paths["ppt_dir"]).as_posix().rstrip("/")
    ppt_out_rel = normalize_rel_path(paths["ppt_out_file"])
    deck_rel = normalize_rel_path(paths["ppt_deck_file"])
    deliv_dir = paths["deliverables_dir"]
    prev_res = _load_prev_manifest_strict(ws_root)
    sm_raw = stage_manifest if stage_manifest is not None else _load_prev_stage_manifest_strict(ws_root)
    sm_res = _stage_manifest_for_cleanup(ws_root, paths, prev_res, sm_raw)

    cleaned: list[str] = []
    conflicts: list[str] = []
    untracked: list[str] = []
    checked_paths: set[str] = set()

    entries: dict[str, dict[str, Any]] = {}
    if sm_res is not None and sm_res.status is Status.PASS and sm_res.data is not None:
        entries.update(collect_stage_manifest_entries(sm_res.data))
    if prev_res.status is Status.PASS and prev_res.data is not None:
        entries.update(collect_manifest_entries(prev_res.data))
    if entries:
        for rel, entry in sorted(entries.items()):
            if is_inside_deliverables(rel, deliv_dir):
                continue
            if not (rel == ppt_out_rel or rel.startswith(ppt_dir_rel + "/")):
                continue
            if not rel.lower().endswith((".pptx", ".pdf")):
                continue
            producer = str(entry.get("producer") or "")
            stage = str(entry.get("stage") or "")
            inputs = [normalize_rel_path(i) for i in (entry.get("inputs") or []) if str(i).strip()]
            is_ppt_generated = (
                producer in ("build_pptx.py", "libreoffice_from_pptx")
                or stage == "ppt"
                or rel == ppt_out_rel
                or deck_rel in inputs
            )
            if not is_ppt_generated:
                continue
            checked_paths.add(rel)
            p_inputs = [deck_rel] if deck_rel in inputs else None
            decision = safe_remove_generated_for_stage(
                ws_root,
                rel,
                prev_res,
                deliverables_dir=deliv_dir,
                allowed_roots=[ppt_dir_rel],
                primary_inputs=p_inputs,
                stage_manifest=sm_res,
            )
            if decision.allowed:
                cleaned.append(rel)
            elif decision.code == "USER_MODIFIED":
                conflicts.append(decision.reason)
            elif decision.code in ("UNREGISTERED", "NOT_GENERATED", "MISSING_INPUT_PROVENANCE"):
                untracked.append(decision.reason)

    ppt_out_fp = ws_root / ppt_out_rel
    if ppt_out_fp.exists() and ppt_out_rel not in cleaned and ppt_out_rel not in checked_paths:
        decision = assess_generated_removal(
            ws_root, ppt_out_rel, prev_res, primary_inputs=[deck_rel], stage_manifest=sm_res
        )
        if decision.code == "USER_MODIFIED":
            conflicts.append(decision.reason)
        else:
            untracked.append(decision.reason)

    return sorted(dict.fromkeys(cleaned)), conflicts, untracked


def build_ppt(
    ws_dir: Path,
    paths: dict[str, str],
    *,
    ppt_cfg: Mapping[str, Any] | None = None,
    stage_manifest: ManifestLoadResult | None = None,
    submission_mode: str | None = None,
) -> dict[str, Any]:
    ws_root = ws_dir.resolve()
    cfg = dict(ppt_cfg or {"origin": "generated"})
    prev_res = _load_prev_manifest_strict(ws_root)
    sm_res = stage_manifest if stage_manifest is not None else _load_prev_stage_manifest_strict(ws_root)
    if sm_res.status is Status.CORRUPT:
        return stage_result(
            "ppt",
            Status.CORRUPT,
            f"Corrupt {STAGE_MANIFEST_FILENAME}: {sm_res.reason}",
            output=sm_res.reason,
        )
    mapped_pngs, updated_pngs, sync_errors, png_src_map, sync_conflicts = sync_ppt_assets(
        ws_root, paths, prev_manifest=prev_res, stage_manifest=sm_res
    )
    provenance: dict[str, dict[str, Any]] = {
        rel_png: {
            "producer": "rasterize_svg_to_png",
            "inputs": [png_src_map[rel_png]],
            "origin": "generated",
        }
        for rel_png in mapped_pngs
        if rel_png in png_src_map
    }
    if sync_conflicts:
        return stage_result(
            "ppt",
            Status.CONFLICT,
            f"Refused to overwrite {len(sync_conflicts)} protected PPT asset file(s)",
            details={"conflicts": sync_conflicts, "provenance": provenance},
            output="\n".join(sync_conflicts),
        )
    if sync_errors:
        return stage_result(
            "ppt",
            Status.FAIL,
            f"Failed to refresh {len(sync_errors)} stale PPT diagram PNG(s) from diagrams/",
            details={"emitted": mapped_pngs, "synced_assets": updated_pngs, "provenance": provenance},
            output="\n".join(sync_errors),
        )

    deck_path = ws_root / paths["ppt_deck_file"]
    deck_state, deck_res = inspect_deck_file(deck_path)
    if deck_state in ("EMPTY", "INVALID"):
        return stage_result(
            "ppt",
            Status.FAIL,
            f"Invalid slide deck at {paths['ppt_deck_file']}",
            output=deck_res.format_error(),
        )
    if deck_state != "READY":
        cleaned, conflicts, untracked = (
            _cleanup_stale_ppt_outputs(ws_root, paths, cfg, stage_manifest=sm_res)
            if deck_state == "MISSING"
            else ([], [], [])
        )
        details: dict[str, Any] = {}
        if mapped_pngs:
            details["emitted"] = mapped_pngs
            details["synced_assets"] = updated_pngs
            details["provenance"] = provenance
        if cleaned:
            details["cleaned"] = cleaned
        if conflicts:
            details["preserved_conflicts"] = conflicts
        if untracked:
            details["preserved_untracked"] = untracked
        notices = conflicts + untracked
        if updated_pngs:
            msg = f"Synced {len(updated_pngs)} PNG asset(s) to ppt/assets/ (no authored slide deck)"
            if cleaned:
                msg += f"; cleaned {len(cleaned)} stale generated PPT file(s)"
            if notices:
                msg += f"; preserved {len(notices)} user/untracked file(s)"
            return stage_result("ppt", Status.PASS, msg, details=details or None, output="\n".join(notices))
        msg = f"No authored slide deck at {paths['ppt_deck_file']}"
        if cleaned:
            msg += f"; cleaned {len(cleaned)} stale generated PPT file(s): {', '.join(cleaned)}"
        if conflicts:
            msg += f"; preserved {len(conflicts)} user-modified PPT file(s)"
        elif untracked:
            msg += f"; preserved {len(untracked)} untracked PPT file(s)"
        return stage_result("ppt", Status.SKIPPED, msg, details=details or None, output="\n".join(notices))

    if not PPT_BUILD_SCRIPT.is_file():
        return stage_result(
            "ppt",
            Status.SKIPPED,
            f"Tool missing: {PPT_BUILD_SCRIPT.name}",
            details={"emitted": mapped_pngs, "synced_assets": updated_pngs, "provenance": provenance}
            if mapped_pngs
            else None,
        )

    out_pptx = ws_root / paths["ppt_out_file"]
    ppt_out_rel = normalize_rel_path(paths["ppt_out_file"])
    # P0-01: protect existing user-modified / untracked / imported pptx before overwriting.
    ppt_conflicts = _check_write_conflicts(ws_root, [ppt_out_rel], prev_res, stage_manifest=sm_res)
    if ppt_conflicts:
        return stage_result(
            "ppt",
            Status.CONFLICT,
            f"Refused to overwrite protected PPT output '{ppt_out_rel}'",
            details={"conflicts": ppt_conflicts, "emitted": mapped_pngs, "synced_assets": updated_pngs, "provenance": provenance},
            output="\n".join(ppt_conflicts),
        )

    # P1-07 & P2-08 (T109-T111): Build into isolated .stage_ppt_<build_id>/ candidate first,
    # pre-write pending_stages["ppt"], atomically os.replace, then promote to stages["ppt"].
    ppt_stage_id = new_build_id("ppt")
    stage_ppt_dir = make_staging_dir(
        ws_root,
        prefix=".stage_ppt_",
        build_id=ppt_stage_id,
        ws_root=ws_root,
        meta={"role": "ppt_staging", "build_id": ppt_stage_id},
    )
    candidate_pptx = stage_ppt_dir / out_pptx.name

    try:
        cmd = [
            sys.executable,
            str(PPT_BUILD_SCRIPT),
            "--workspace",
            str(ws_root),
            "--spec",
            str(deck_path),
            "--out",
            str(candidate_pptx),
        ]
        if submission_mode in ("sample", "identified", "anonymous"):
            cmd.extend(["--submission-mode", submission_mode])
            if submission_mode == "anonymous":
                cmd.append("--anonymous")
        proc = run_cmd(cmd)
        if proc.returncode != 0 or not candidate_pptx.is_file():
            return stage_result(
                "ppt",
                Status.FAIL,
                f"build_pptx.py exited {proc.returncode}",
                details={"emitted": mapped_pngs, "synced_assets": updated_pngs, "provenance": provenance}
                if mapped_pngs
                else None,
                output=trim_output(proc.stderr or proc.stdout),
            )

        deck_rel = normalize_rel_path(deck_path.resolve().relative_to(ws_root).as_posix())
        ppt_inputs = [deck_rel]
        facts_path = ws_root / paths["facts_file"]
        if facts_path.is_file():
            ppt_inputs.append(normalize_rel_path(facts_path.resolve().relative_to(ws_root).as_posix()))
        ppt_img_deps = extract_ppt_image_deps(ws_root, deck_path)
        for dep_rel in ppt_img_deps.deps:
            if dep_rel not in ppt_inputs:
                ppt_inputs.append(dep_rel)
        ppt_origin = str(cfg.get("origin") or "generated").strip().lower()
        provenance[ppt_out_rel] = {
            "producer": "build_pptx.py",
            "inputs": list(ppt_inputs),
            "origin": ppt_origin,
        }

        cand_sha = sha256_file(candidate_pptx)
        cand_size = candidate_pptx.stat().st_size
        pending_entries: list[dict[str, Any]] = [
            make_pending_stage_entry(
                ws_root,
                ppt_out_rel,
                stage="ppt",
                producer="build_pptx.py",
                inputs=ppt_inputs,
                sha256=cand_sha,
                size=cand_size,
                build_id=ppt_stage_id,
                origin=ppt_origin,
            )
        ]
        produced_hashes: dict[str, str] = {ppt_out_rel: cand_sha}
        for rel_png in mapped_pngs:
            png_fp = ws_root / rel_png
            if png_fp.is_file() and not png_fp.is_symlink():
                png_sha = sha256_file(png_fp)
                produced_hashes[rel_png] = png_sha
                prov_png = provenance.get(rel_png) or {}
                pending_entries.append(
                    make_pending_stage_entry(
                        ws_root,
                        rel_png,
                        stage="ppt",
                        producer=str(prov_png.get("producer") or "rasterize_svg_to_png"),
                        inputs=prov_png.get("inputs") or [],
                        sha256=png_sha,
                        size=png_fp.stat().st_size,
                        build_id=ppt_stage_id,
                        origin=str(prov_png.get("origin") or "generated"),
                    )
                )

        # Pre-write pending stage manifest BEFORE replacing out_pptx (T109/T110).
        try:
            record_pending_stage_artifacts(ws_root, "ppt", pending_entries, ppt_stage_id)
        except (OSError, ValueError) as exc:
            return stage_result(
                "ppt",
                Status.FAIL,
                f"Failed to record pending PPT stage manifest (existing {ppt_out_rel} preserved): {exc}",
                details={
                    "reason": "PENDING_STAGE_MANIFEST_FAILED",
                    "preserved_previous": out_pptx.is_file(),
                },
                output=str(exc),
            )

        # Atomic replace with OSError guard for Windows Office locks / ENOSPC (T111).
        try:
            out_pptx.parent.mkdir(parents=True, exist_ok=True)
            os.replace(candidate_pptx, out_pptx)
        except OSError as exc:
            try:
                clear_pending_stage_artifacts(ws_root, "ppt")
            except Exception:
                pass
            return stage_result(
                "ppt",
                Status.FAIL,
                f"Failed to replace '{ppt_out_rel}' (file may be locked or open in PowerPoint/Office; existing output preserved): {exc}",
                details={
                    "reason": "PPT_COMMIT_IO_ERROR",
                    "errno": exc.errno,
                    "preserved_previous": out_pptx.is_file(),
                },
                output=str(exc),
            )

        # Promote pending_stages["ppt"] -> stages["ppt"] after successful replace.
        try:
            promote_pending_stage_artifacts(ws_root, "ppt")
        except (OSError, ValueError) as exc:
            return stage_result(
                "ppt",
                Status.FAIL,
                f"Failed to promote pending PPT stage manifest: {exc}",
                details={"reason": "STAGE_MANIFEST_PROMOTE_FAILED"},
                output=str(exc),
            )

        emitted = sorted(dict.fromkeys([ppt_out_rel] + mapped_pngs))
        sync_note = f" (synced {len(updated_pngs)}/{len(mapped_pngs)} asset PNG(s))" if mapped_pngs else ""
        return stage_result(
            "ppt",
            Status.PASS,
            f"Built {paths['ppt_out_file']} from {paths['ppt_deck_file']}{sync_note}",
            details={
                "emitted": emitted,
                "produced_hashes": produced_hashes,
                "synced_assets": updated_pngs,
                "provenance": provenance,
            },
        )
    finally:
        try:
            _finalize_managed_marker_for_cleanup(stage_ppt_dir, role="ppt_staging", build_id=ppt_stage_id)
            safe_rmtree(stage_ppt_dir, ws_root, preserve_unmanaged=True)
        except Exception:
            pass


def _cleanup_stale_typst_outputs(
    ws_root: Path,
    paths: dict[str, str],
    *,
    report_cfg: Mapping[str, Any],
    ppt_cfg: Mapping[str, Any],
    stage_manifest: ManifestLoadResult | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Safely remove previously Typst-generated PDFs inside ``report/`` or ``ppt/`` ONLY."""
    report_imported = str(report_cfg.get("origin") or "generated").strip().lower() == "imported"
    ppt_imported = str(ppt_cfg.get("origin") or "generated").strip().lower() == "imported"
    report_dir_rel = Path(paths["report_dir"]).as_posix().rstrip("/")
    ppt_dir_rel = Path(paths["ppt_dir"]).as_posix().rstrip("/")
    report_prefix = report_dir_rel + "/"
    ppt_prefix = ppt_dir_rel + "/"
    deliv_dir = paths["deliverables_dir"]

    prev_res = _load_prev_manifest_strict(ws_root)
    sm_raw = stage_manifest if stage_manifest is not None else _load_prev_stage_manifest_strict(ws_root)
    sm_res = _stage_manifest_for_cleanup(ws_root, paths, prev_res, sm_raw)
    entries: dict[str, dict[str, Any]] = {}
    if sm_res is not None and sm_res.status is Status.PASS and sm_res.data is not None:
        entries.update(collect_stage_manifest_entries(sm_res.data))
    if prev_res.status is Status.PASS and prev_res.data is not None:
        entries.update(collect_manifest_entries(prev_res.data))
    if not entries:
        return [], [], []
    cleaned: list[str] = []
    conflicts: list[str] = []
    untracked: list[str] = []

    for rel, entry in sorted(entries.items()):
        if is_inside_deliverables(rel, deliv_dir):
            continue
        if not rel.lower().endswith(".pdf"):
            continue
        producer = str(entry.get("producer") or "")
        stage = str(entry.get("stage") or "")
        if stage != "typst" and producer != "typst":
            continue
        if rel.startswith(report_prefix) and report_imported:
            continue
        if rel.startswith(ppt_prefix) and ppt_imported:
            continue

        inputs = [normalize_rel_path(i) for i in (entry.get("inputs") or []) if str(i).strip()]
        typ_inputs = [i for i in inputs if i.lower().endswith(".typ")]
        if not typ_inputs:
            untracked.append(f"Preserved '{rel}': missing .typ input provenance")
            continue

        decision = safe_remove_generated_for_stage(
            ws_root,
            rel,
            prev_res,
            deliverables_dir=deliv_dir,
            allowed_roots=[report_dir_rel, ppt_dir_rel],
            primary_inputs=typ_inputs,
            stage_manifest=sm_res,
        )
        if decision.allowed:
            cleaned.append(rel)
        elif decision.code == "USER_MODIFIED":
            conflicts.append(decision.reason)
        elif decision.code in ("UNREGISTERED", "NOT_GENERATED", "MISSING_INPUT_PROVENANCE"):
            untracked.append(decision.reason)
    return sorted(dict.fromkeys(cleaned)), conflicts, untracked


def build_typst(
    ws_dir: Path,
    paths: dict[str, str],
    *,
    report_cfg: Mapping[str, Any] | None = None,
    ppt_cfg: Mapping[str, Any] | None = None,
    stage_manifest: ManifestLoadResult | None = None,
) -> dict[str, Any]:
    ws_root = ws_dir.resolve()
    r_cfg = dict(report_cfg or {"origin": "generated"})
    p_cfg = dict(ppt_cfg or {"origin": "generated"})
    prev_res = _load_prev_manifest_strict(ws_root)
    sm_res = stage_manifest if stage_manifest is not None else _load_prev_stage_manifest_strict(ws_root)
    if sm_res.status is Status.CORRUPT:
        return stage_result(
            "typst",
            Status.CORRUPT,
            f"Corrupt {STAGE_MANIFEST_FILENAME}: {sm_res.reason}",
            output=sm_res.reason,
        )

    mapped_assets, updated_assets, svg_src_map, svg_conflicts = sync_report_assets(
        ws_root, paths, prev_manifest=prev_res, stage_manifest=sm_res
    )
    provenance: dict[str, dict[str, Any]] = {
        rel_svg: {
            "producer": "sync_report_assets",
            "inputs": [svg_src_map[rel_svg]],
            "origin": "generated",
        }
        for rel_svg in mapped_assets
        if rel_svg in svg_src_map
    }
    if svg_conflicts:
        return stage_result(
            "typst",
            Status.CONFLICT,
            f"Refused to overwrite {len(svg_conflicts)} protected report asset file(s)",
            details={"conflicts": svg_conflicts, "provenance": provenance},
            output="\n".join(svg_conflicts),
        )

    typ_files = list_top_typ_files(ws_root / paths["report_dir"]) + list_top_typ_files(ws_root / paths["ppt_dir"])
    typst_bin = find_typst_bin()
    if typ_files and typst_bin:
        planned_pdfs = [
            normalize_rel_path(tf.with_suffix(".pdf").resolve().relative_to(ws_root).as_posix())
            for tf in typ_files
        ]
        pdf_conflicts = _check_write_conflicts(ws_root, planned_pdfs, prev_res, stage_manifest=sm_res)
        if pdf_conflicts:
            return stage_result(
                "typst",
                Status.CONFLICT,
                f"Refused to overwrite {len(pdf_conflicts)} protected Typst PDF file(s)",
                details={"conflicts": pdf_conflicts, "emitted": mapped_assets, "synced_assets": updated_assets, "provenance": provenance},
                output="\n".join(pdf_conflicts),
            )

    cleaned, conflicts, untracked = _cleanup_stale_typst_outputs(
        ws_root,
        paths,
        report_cfg=r_cfg,
        ppt_cfg=p_cfg,
        stage_manifest=sm_res,
    )
    notices = conflicts + untracked

    if not typ_files:
        details: dict[str, Any] = {}
        if mapped_assets:
            details["emitted"] = mapped_assets
            details["synced_assets"] = updated_assets
            details["provenance"] = provenance
        if cleaned:
            details["cleaned"] = cleaned
        if conflicts:
            details["preserved_conflicts"] = conflicts
        if untracked:
            details["preserved_untracked"] = untracked
        if updated_assets:
            msg = f"Synced {len(updated_assets)} SVG asset(s) to report/assets/ (no top-level .typ documents)"
            if cleaned:
                msg += f"; cleaned {len(cleaned)} stale generated PDF(s)"
            return stage_result("typst", Status.PASS, msg, details=details or None, output="\n".join(notices))
        msg = f"No top-level .typ documents in {paths['report_dir']}/ or {paths['ppt_dir']}/"
        if cleaned:
            msg += f"; cleaned {len(cleaned)} stale generated PDF(s): {', '.join(cleaned)}"
        if conflicts:
            msg += f"; preserved {len(conflicts)} user-modified PDF(s)"
        return stage_result("typst", Status.SKIPPED, msg, details=details or None, output="\n".join(notices))

    if not typst_bin:
        details = {"emitted": mapped_assets, "synced_assets": updated_assets, "provenance": provenance} if mapped_assets else {}
        if cleaned:
            details["cleaned"] = cleaned
        if conflicts:
            details["preserved_conflicts"] = conflicts
        if untracked:
            details["preserved_untracked"] = untracked
        return stage_result(
            "typst",
            Status.SKIPPED,
            "typst CLI not found on PATH",
            details=details or None,
            output="\n".join(notices),
        )

    report_prefix = Path(paths["report_dir"]).as_posix().rstrip("/") + "/"
    tables_prefix = normalize_rel_path(paths["tables_dir"]).rstrip("/") + "/"
    emitted: list[str] = list(mapped_assets)
    errors: list[str] = []
    compiled = 0

    for typ_file in typ_files:
        pdf_file = typ_file.with_suffix(".pdf")
        typ_rel = normalize_rel_path(typ_file.resolve().relative_to(ws_root).as_posix())
        before = snapshot_files(typ_file.parent)
        proc = run_cmd([typst_bin, "compile", "--root", str(ws_root), str(typ_file), str(pdf_file)])
        if proc.returncode != 0:
            err_msg = trim_output(proc.stderr or proc.stdout, max_lines=6)
            errors.append(f"{typ_rel}: {err_msg or f'exit {proc.returncode}'}")
        else:
            compiled += 1
            after = snapshot_files(typ_file.parent)
            changed = diff_emitted(ws_root, before, after)
            out_rels = changed if changed else [normalize_rel_path(pdf_file.resolve().relative_to(ws_root).as_posix())]
            typ_inputs = [typ_rel]
            typ_deps = extract_typst_deps(ws_root, typ_file)
            for dep_rel in typ_deps.deps:
                norm_dep = normalize_rel_path(dep_rel)
                if norm_dep and norm_dep not in typ_inputs and not norm_dep.startswith(tables_prefix):
                    typ_inputs.append(norm_dep)
            for rel_out in out_rels:
                if rel_out.lower().endswith(".pdf"):
                    origin = (
                        str(r_cfg.get("origin") or "generated").strip().lower()
                        if rel_out.startswith(report_prefix)
                        else str(p_cfg.get("origin") or "generated").strip().lower()
                    )
                    provenance[rel_out] = {"producer": "typst", "inputs": list(typ_inputs), "origin": origin}
            emitted.extend(out_rels)

    emitted = sorted(dict.fromkeys(emitted))
    produced_hashes = _freeze_produced_hashes(ws_root, emitted)
    sync_note = f", synced {len(updated_assets)}/{len(mapped_assets)} asset SVG(s)" if mapped_assets else ""
    details = {"emitted": emitted, "produced_hashes": produced_hashes, "synced_assets": updated_assets, "provenance": provenance}
    if cleaned:
        details["cleaned"] = cleaned
    if conflicts:
        details["preserved_conflicts"] = conflicts
    if untracked:
        details["preserved_untracked"] = untracked
    if errors:
        return stage_result(
            "typst",
            Status.FAIL,
            f"{len(errors)}/{len(typ_files)} Typst doc(s) failed ({compiled} ok{sync_note})",
            details=details,
            output="\n".join(errors + notices),
        )
    return stage_result(
        "typst",
        Status.PASS,
        f"Compiled {compiled} Typst doc(s) (--root .{sync_note}) -> {len(emitted)} file(s)",
        details=details,
        output="\n".join(notices),
    )
