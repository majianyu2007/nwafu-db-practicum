#!/usr/bin/env python3
"""End-to-end tests for scripts/ppt/build_pptx.py (pure Python 3 stdlib)."""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import struct
import subprocess
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path
from xml.etree import ElementTree as ET

SCRIPT_DIR = Path(__file__).resolve().parent
BUILD_SCRIPT = SCRIPT_DIR / "build_pptx.py"
AUDIT_SCRIPT = SCRIPT_DIR / "audit_pptx_quality.py"
SAMPLE_SPEC = SCRIPT_DIR / "examples" / "sample_defense_deck.json"

RELS_NS = {"r": "http://schemas.openxmlformats.org/package/2006/relationships"}
CT_NS = {"ct": "http://schemas.openxmlformats.org/package/2006/content-types"}


def make_tiny_png(width: int = 320, height: int = 180, rgb: tuple[int, int, int] = (27, 94, 32)) -> bytes:
    """Create a valid minimal RGB PNG using only Python stdlib (`struct`, `zlib`)."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    raw_row = b"\x00" + bytes(rgb) * width
    raw_data = raw_row * height
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw_data, level=9))
        + chunk(b"IEND", b"")
    )


def make_minimal_jpeg_bytes(width: int = 400, height: int = 300) -> bytes:
    """Minimal synthetic JPEG header carrying SOF0 dimensions for parser testing."""
    sof0_payload = struct.pack(">BHHB", 8, height, width, 3) + b"\x01\x11\x00\x02\x11\x00\x03\x11\x00"
    return (
        b"\xff\xd8"
        b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        b"\xff\xc0" + struct.pack(">H", len(sof0_payload) + 2) + sof0_payload
        + b"\xff\xd9"
    )


def validate_ooxml_package(pptx_path: Path, expected_slides: int, expected_notes: int, expected_media: int) -> None:
    """Verify ZIP integrity, XML well-formedness, Content_Types coverage, and rel targets."""
    assert pptx_path.exists() and pptx_path.stat().st_size > 0
    with zipfile.ZipFile(pptx_path, "r") as zf:
        bad = zf.testzip()
        assert bad is None, f"Corrupt ZIP entry: {bad}"
        names = set(zf.namelist())

        for name in sorted(names):
            if name.endswith(".xml") or name.endswith(".rels"):
                ET.fromstring(zf.read(name))

        for req in (
            "[Content_Types].xml",
            "_rels/.rels",
            "docProps/core.xml",
            "docProps/app.xml",
            "ppt/presentation.xml",
            "ppt/_rels/presentation.xml.rels",
            "ppt/theme/theme1.xml",
            "ppt/slideMasters/slideMaster1.xml",
            "ppt/slideLayouts/slideLayout1.xml",
            "ppt/notesMasters/notesMaster1.xml",
        ):
            assert req in names, f"Missing required OOXML part: {req}"

        slides = sorted(n for n in names if n.startswith("ppt/slides/slide") and n.endswith(".xml"))
        notes = sorted(n for n in names if n.startswith("ppt/notesSlides/notesSlide") and n.endswith(".xml"))
        media = sorted(n for n in names if n.startswith("ppt/media/"))
        assert len(slides) == expected_slides, f"expected {expected_slides} slides, got {len(slides)}"
        assert len(notes) == expected_notes, f"expected {expected_notes} notes, got {len(notes)}"
        assert len(media) == expected_media, f"expected {expected_media} media, got {len(media)}"

        for rel_file in sorted(n for n in names if n.endswith(".rels")):
            root = ET.fromstring(zf.read(rel_file))
            base_dir = "" if rel_file == "_rels/.rels" else posixpath.dirname(posixpath.dirname(rel_file))
            for rel in root.findall("r:Relationship", RELS_NS):
                if rel.get("TargetMode") == "External":
                    continue
                target = rel.get("Target", "")
                assert target, f"Empty target in {rel_file}"
                resolved = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(base_dir, target))
                assert resolved in names, f"Broken relationship in {rel_file}: {target} -> {resolved}"

        ct_root = ET.fromstring(zf.read("[Content_Types].xml"))
        defaults = {d.get("Extension", "").lower() for d in ct_root.findall("ct:Default", CT_NS)}
        overrides = {o.get("PartName", "") for o in ct_root.findall("ct:Override", CT_NS)}
        for s in slides + notes:
            assert f"/{s}" in overrides, f"Missing Content_Types Override for /{s}"
        for m in media:
            ext = Path(m).suffix.lstrip(".").lower()
            assert ext in defaults, f"Missing Content_Types Default for extension '.{ext}' ({m})"


def test_sample_defense_deck(tmp: Path) -> None:
    out = tmp / "sample_defense.pptx"
    proc = subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), "--spec", str(SAMPLE_SPEC), "--out", str(out), "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc.returncode == 0, f"build_pptx failed ({proc.returncode}):\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"
    summary = json.loads(proc.stdout)
    assert summary["slide_count"] == 9, summary
    assert summary["notes_count"] == 9, summary
    assert summary["media_count"] == 0, summary
    assert summary["audit"]["finding_counts"]["high"] == 0, summary["audit"]["findings"]
    assert summary["audit"]["finding_counts"]["medium"] == 0, summary["audit"]["findings"]
    # Sample deck intentionally carries placeholder cover/closing names reported as low in draft profile.
    assert all(f["code"] == "unfilled_template_field" for f in summary["audit"]["findings"]), summary["audit"]["findings"]

    validate_ooxml_package(out, expected_slides=9, expected_notes=9, expected_media=0)

    # Confirm zero pacing tags / takeaway banners / placeholder boxes inside slide XML
    with zipfile.ZipFile(out, "r") as zf:
        for i in range(1, 10):
            raw = zf.read(f"ppt/slides/slide{i}.xml").decode("utf-8")
            for forbidden in ("建议用时", "本页要点", "待补截图", "PlaceholderBox", "TakeawayStrip", "PaceHint"):
                assert forbidden not in raw, f"Forbidden token '{forbidden}' found on slide {i}"
        closing_raw = zf.read("ppt/slides/slide9.xml").decode("utf-8")
        assert "请各位老师批评指正！" in closing_raw, "Closing banner missing on slide 9"

    audit_json = tmp / "audit.json"
    audit_proc = subprocess.run(
        [
            sys.executable, str(AUDIT_SCRIPT), str(out),
            "--expected-minutes", "5",
            "--json", str(audit_json),
            "--fail-on", "medium",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert audit_proc.returncode == 0, f"audit failed:\n{audit_proc.stdout}\n{audit_proc.stderr}"
    audit_data = json.loads(audit_json.read_text(encoding="utf-8"))
    assert audit_data["finding_counts"]["high"] == 0, audit_data["findings"]
    assert audit_data["finding_counts"]["medium"] == 0, audit_data["findings"]
    assert 3.5 <= audit_data["estimated_speaking_minutes"] <= 5.75, audit_data["estimated_speaking_minutes"]


def test_legacy_takeaway_ignored_and_no_empty_placeholder(tmp: Path) -> None:
    spec = {
        "title": "兼容性测试",
        "expected_minutes": 1,
        "slides": [
            {
                "type": "two_col",
                "kicker": "01 · 测试",
                "title": "没有右图时自动铺满且不画空白框",
                "left_title": "说明",
                "bullets": [
                    { "lead": "自动全宽", "text": "没有图片或图表时自动使用全宽排版。" },
                    { "lead": "忽略旧字段", "text": "即使传入旧版底部总结条字段也不再绘制。" },
                ],
                "takeaway": "本页要点：这一句不应出现在幻灯片 XML 里",
                "seconds": 30,
                "notes": "这一页验证没有右侧配图时，正文能自动排成整洁的全宽页面，并且字号足够清晰。" * 2,
            },
            {
                "type": "closing",
                "title": "请各位老师批评指正！",
                "seconds": 15,
                "notes": "感谢各位老师和同学，汇报到此结束，请各位老师批评指正。",
            },
        ],
    }
    spec_path = tmp / "compat.json"
    spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    out_pptx = tmp / "compat.pptx"
    proc = subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), "--spec", str(spec_path), "--out", str(out_pptx), "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc.returncode == 0, f"compat build failed:\n{proc.stdout}\n{proc.stderr}"
    summary = json.loads(proc.stdout)
    assert summary["audit"]["finding_counts"]["high"] == 0, summary["audit"]["findings"]
    assert summary["audit"]["finding_counts"]["medium"] == 0, summary["audit"]["findings"]

    with zipfile.ZipFile(out_pptx, "r") as zf:
        s1 = zf.read("ppt/slides/slide1.xml").decode("utf-8")
        assert "建议用时" not in s1
        assert "本页要点" not in s1
        assert "prstDash val=\"dash\"" not in s1


def test_embedded_png_and_jpeg_parser(tmp: Path) -> None:
    sys.path.insert(0, str(SCRIPT_DIR))
    import build_pptx  # type: ignore

    png_path = tmp / "er_sample.png"
    png_path.write_bytes(make_tiny_png(640, 360))
    ext, ctype, w, h = build_pptx.detect_image_info(png_path)
    assert (ext, ctype, w, h) == ("png", "image/png", 640, 360), (ext, ctype, w, h)

    jpg_path = tmp / "shot.jpg"
    jpg_path.write_bytes(make_minimal_jpeg_bytes(400, 300))
    ext, ctype, w, h = build_pptx.detect_image_info(jpg_path)
    assert (ext, ctype, w, h) == ("jpeg", "image/jpeg", 400, 300), (ext, ctype, w, h)

    spec = {
        "title": "含插图与转义字符测试",
        "expected_minutes": 1,
        "slides": [
            {
                "type": "two_col",
                "kicker": "测试 · 嵌入 PNG",
                "title": "全局 E-R 图原生嵌入与等比缩放",
                "bullets": [
                    "PNG 宽高由标准库解析",
                    "居中放置且不写入裁剪属性",
                ],
                "image": str(png_path.name),
                "caption": "图 1：合成 640x360 PNG 测试图",
                "seconds": 30,
                "notes": "这一页测试嵌入真实 PNG 图片并按宽高比等比缩放，同时确认没有触发任何裁剪或越界问题。" * 2,
            },
            {
                "type": "code",
                "kicker": "测试 · XML 转义",
                "title": "包含比较运算符与引号的 SQL 片段",
                "filename": "escape_check.sql",
                "code": [
                    "IF v_cnt <= 0 AND v_flag <> 'Y' THEN",
                    "  RAISE_APPLICATION_ERROR(-20001, 'A & B 异常');",
                    "END IF;",
                ],
                "highlights": [
                    { "lead": "字符安全", "text": "自动转义 <、>、& 与引号，保证 XML 严格合法。" }
                ],
                "seconds": 30,
                "notes": "这一页验证 SQL 片段包含小于号、大于号、与符号和单引号时，生成的幻灯片 XML 依然合法。" * 2,
            },
        ],
    }
    spec_path = tmp / "img_deck.json"
    spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    out_pptx = tmp / "img_deck.pptx"

    proc = subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), "--spec", str(spec_path), "--out", str(out_pptx), "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc.returncode == 0, f"img deck build failed:\n{proc.stdout}\n{proc.stderr}"
    summary = json.loads(proc.stdout)
    assert summary["media_count"] == 1, summary
    assert summary["audit"]["finding_counts"]["high"] == 0, summary["audit"]["findings"]
    assert summary["audit"]["finding_counts"]["medium"] == 0, summary["audit"]["findings"]

    validate_ooxml_package(out_pptx, expected_slides=2, expected_notes=2, expected_media=1)


def test_image_object_contract_and_hidden_dir(tmp: Path) -> None:
    """T63: image object {path, fit, alt} and hidden directory (.assets/) work seamlessly."""
    assets_dir = tmp / ".assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    png_path = assets_dir / "er_obj.png"
    png_path.write_bytes(make_tiny_png(640, 360))

    spec_contain = {
        "title": "image 对象契约测试",
        "expected_minutes": 1,
        "slides": [
            {
                "type": "two_col",
                "kicker": "测试 · contain",
                "title": "对象格式 image 字段与隐藏目录支持",
                "bullets": [
                    "支持 path / fit / alt 对象结构",
                    "隐藏目录 .assets/ 不被 lstrip 截断",
                ],
                "image": {"path": ".assets/er_obj.png", "fit": "contain", "alt": "全局 E-R 图对象测试"},
                "seconds": 30,
                "notes": "这一页测试 image 字段使用对象结构传入隐藏目录路径、contain 缩放和替代文本 alt。" * 3,
            },
        ],
    }
    contain_spec_path = tmp / "img_obj_contain.json"
    contain_spec_path.write_text(json.dumps(spec_contain, ensure_ascii=False), encoding="utf-8")
    contain_pptx = tmp / "img_obj_contain.pptx"

    proc = subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), "--spec", str(contain_spec_path), "--out", str(contain_pptx), "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc.returncode == 0, f"img obj contain build failed:\n{proc.stdout}\n{proc.stderr}"
    summary = json.loads(proc.stdout)
    assert summary["media_count"] == 1, summary
    assert summary["audit"]["finding_counts"]["high"] == 0, summary["audit"]["findings"]
    validate_ooxml_package(contain_pptx, expected_slides=1, expected_notes=1, expected_media=1)

    with zipfile.ZipFile(contain_pptx, "r") as zf:
        s1 = zf.read("ppt/slides/slide1.xml").decode("utf-8")
        assert 'descr="全局 E-R 图对象测试"' in s1, s1
        assert "<a:srcRect" not in s1, "contain mode must not emit srcRect crop"

    spec_cover = {
        "title": "image cover 契约测试",
        "expected_minutes": 1,
        "slides": [
            {
                "type": "two_col",
                "kicker": "测试 · cover",
                "title": "cover 模式写入裁剪属性并保留 alt",
                "bullets": [
                    "fit=cover 时居中裁剪填满容器",
                ],
                "image": {"path": ".assets/er_obj.png", "fit": "cover", "alt": "cover 裁剪测试"},
                "seconds": 30,
                "notes": "这一页测试 image 对象使用 cover 填充模式时，能够写入居中的裁剪属性和描述文本。" * 2,
            },
        ],
    }
    cover_spec_path = tmp / "img_obj_cover.json"
    cover_spec_path.write_text(json.dumps(spec_cover, ensure_ascii=False), encoding="utf-8")
    cover_pptx = tmp / "img_obj_cover.pptx"

    proc_cover = subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), "--spec", str(cover_spec_path), "--out", str(cover_pptx), "--no-audit", "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc_cover.returncode == 0, f"img obj cover build failed:\n{proc_cover.stdout}\n{proc_cover.stderr}"
    validate_ooxml_package(cover_pptx, expected_slides=1, expected_notes=1, expected_media=1)

    with zipfile.ZipFile(cover_pptx, "r") as zf:
        s2 = zf.read("ppt/slides/slide1.xml").decode("utf-8")
        assert 'descr="cover 裁剪测试"' in s2, s2
        assert "<a:srcRect" in s2, "cover mode should emit srcRect crop when aspect ratios differ"

    # Reject invalid image object contract (empty path / bad fit)
    sys.path.insert(0, str(SCRIPT_DIR))
    import build_pptx  # type: ignore

    for bad_spec in ({"fit": "contain"}, {"path": ""}, {"path": "a.png", "fit": "stretch"}):
        try:
            build_pptx._resolve_image_spec(bad_spec)
        except ValueError:
            pass
        else:
            raise AssertionError(f"Expected ValueError for invalid image spec: {bad_spec}")


def test_workspace_asset_resolution_beats_cwd(tmp: Path) -> None:
    """T75/T76/T77: --workspace resolves from ws root and NEVER falls back to CWD."""
    sys.path.insert(0, str(SCRIPT_DIR))
    import build_pptx  # type: ignore

    ws = tmp / "ws"
    deck_dir = ws / "ppt"
    deck_dir.mkdir(parents=True, exist_ok=True)
    fake_cwd = tmp / "fake_cwd"
    fake_cwd.mkdir(parents=True, exist_ok=True)

    ws_png_bytes = make_tiny_png(512, 512, rgb=(27, 94, 32))
    cwd_png_bytes = make_tiny_png(256, 256, rgb=(180, 30, 30))
    (ws / "figure.png").write_bytes(ws_png_bytes)
    (fake_cwd / "figure.png").write_bytes(cwd_png_bytes)

    spec = {
        "title": "工作区资源解析测试",
        "expected_minutes": 1,
        "slides": [
            {
                "type": "two_col",
                "kicker": "测试 · workspace",
                "title": "工作区图片优先且绝不回退到进程当前目录",
                "bullets": [
                    "workspace/figure.png 为 512x512",
                    "CWD/figure.png 为 256x256 同名干扰图",
                ],
                "image": "figure.png",
                "seconds": 30,
                "notes": "验证指定工作区时严格嵌入工作区根目录图片，绝不误用当前目录同名图片。" * 2,
            },
        ],
    }
    spec_path = deck_dir / "deck.json"
    spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    out_cli = tmp / "ws_cli.pptx"

    # 1. CLI --workspace must embed ws/figure.png (512x512), NOT fake_cwd/figure.png (256x256)
    proc = subprocess.run(
        [
            sys.executable,
            str(BUILD_SCRIPT),
            "--spec", str(spec_path),
            "--out", str(out_cli),
            "--workspace", str(ws),
            "--no-audit",
            "--json",
        ],
        cwd=str(fake_cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc.returncode == 0, f"build_pptx --workspace failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"
    with zipfile.ZipFile(out_cli, "r") as zf:
        embedded = zf.read("ppt/media/image1.png")
    assert embedded == ws_png_bytes, "Embedded image did not match workspace/figure.png!"
    embedded_path = tmp / "embedded_check.png"
    embedded_path.write_bytes(embedded)
    _, _, ew, eh = build_pptx.detect_image_info(embedded_path)
    assert (ew, eh) == (512, 512), f"Expected 512x512 from workspace, got {(ew, eh)}"

    # 2. Programmatic build_pptx(..., workspace=ws) matches CLI behavior
    out_api = tmp / "ws_api.pptx"
    prev_cwd = Path.cwd()
    try:
        os.chdir(fake_cwd)
        build_pptx.build_pptx(spec_path, out_api, workspace=ws)
    finally:
        os.chdir(prev_cwd)
    with zipfile.ZipFile(out_api, "r") as zf:
        assert zf.read("ppt/media/image1.png") == ws_png_bytes

    # 3. Missing image in workspace must FAIL instead of falling back to CWD decoy
    (ws / "figure.png").unlink()
    out_missing = tmp / "ws_missing.pptx"
    proc_missing = subprocess.run(
        [
            sys.executable,
            str(BUILD_SCRIPT),
            "--spec", str(spec_path),
            "--out", str(out_missing),
            "--workspace", str(ws),
            "--no-audit",
            "--json",
        ],
        cwd=str(fake_cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc_missing.returncode != 0, "Expected failure when image is missing in workspace even if CWD has decoy!"
    assert not out_missing.exists(), "Output PPTX should not be created when asset is missing in workspace!"


def test_atomic_candidate_commit_preserves_previous_output(tmp: Path) -> None:
    """T85/T86: failed built-in audit removes candidate and leaves prior defense.pptx byte-identical."""
    out_pptx = tmp / "defense.pptx"
    spec_path = tmp / "atomic_deck.json"

    good_spec = {
        "title": "原子提交测试",
        "author": "张三",
        "expected_minutes": 1,
        "slides": [
            {
                "type": "bullets",
                "kicker": "01 · 正常版",
                "title": "有效版本应原子发布到正式路径",
                "bullets": [
                    "先写入同目录临时候选文件",
                    "审计通过后再执行原子替换",
                ],
                "seconds": 30,
                "notes": "这是第一版有效的汇报演示文稿，用于验证后续构建失败时不会覆盖旧版成品。" * 2,
            },
            {
                "type": "closing",
                "title": "请各位老师批评指正！",
                "seconds": 15,
                "notes": "感谢各位老师，汇报结束。" * 2,
            },
        ],
    }
    spec_path.write_text(json.dumps(good_spec, ensure_ascii=False), encoding="utf-8")
    proc_ok = subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), "--spec", str(spec_path), "--out", str(out_pptx), "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc_ok.returncode == 0, f"initial build failed:\n{proc_ok.stdout}\n{proc_ok.stderr}"
    ok_summary = json.loads(proc_ok.stdout)
    assert ok_summary["published"] is True, ok_summary
    orig_bytes = out_pptx.read_bytes()
    orig_sha = hashlib.sha256(orig_bytes).hexdigest()

    # Now introduce an internal script leak to trigger audit high > 0
    bad_spec = json.loads(json.dumps(good_spec, ensure_ascii=False))
    bad_spec["slides"][0]["bullets"].append("运行 check_artifacts.py 校验输出")
    spec_path.write_text(json.dumps(bad_spec, ensure_ascii=False), encoding="utf-8")

    proc_fail = subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), "--spec", str(spec_path), "--out", str(out_pptx), "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc_fail.returncode != 0, f"expected non-zero exit when audit has high>0:\n{proc_fail.stdout}"
    fail_summary = json.loads(proc_fail.stdout)
    assert fail_summary["published"] is False, fail_summary
    assert fail_summary["audit"]["finding_counts"]["high"] > 0, fail_summary["audit"]["findings"]

    # Previous defense.pptx must be 100% byte-identical and no candidate file may remain
    after_bytes = out_pptx.read_bytes()
    assert hashlib.sha256(after_bytes).hexdigest() == orig_sha
    assert after_bytes == orig_bytes
    leftovers = list(tmp.glob("*.candidate.*.pptx")) + list(tmp.glob(".*.candidate.*.pptx"))
    assert not leftovers, f"leftover candidate files found: {leftovers}"

    # Fixing deck.json and retrying succeeds cleanly and publishes the new artifact
    fixed_spec = json.loads(json.dumps(good_spec, ensure_ascii=False))
    fixed_spec["slides"][0]["bullets"].append("修复后重试构建并原子替换")
    spec_path.write_text(json.dumps(fixed_spec, ensure_ascii=False), encoding="utf-8")
    proc_retry = subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), "--spec", str(spec_path), "--out", str(out_pptx), "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc_retry.returncode == 0, f"retry build failed:\n{proc_retry.stdout}\n{proc_retry.stderr}"
    retry_summary = json.loads(proc_retry.stdout)
    assert retry_summary["published"] is True, retry_summary
    assert hashlib.sha256(out_pptx.read_bytes()).hexdigest() != orig_sha
    assert not list(tmp.glob(".*.candidate.*.pptx"))


def test_anonymous_build_strips_core_creator_metadata(tmp: Path) -> None:
    spec = {
        "title": "匿名元数据测试",
        "author": "张三",
        "expected_minutes": 1,
        "slides": [
            {
                "type": "closing",
                "title": "请各位老师批评指正！",
                "meta": [{"label": "汇报人", "value": "匿名汇报人"}],
                "seconds": 30,
                "notes": "感谢各位老师评阅本次课程设计汇报。" * 3,
            }
        ],
    }
    spec_path = tmp / "anon_meta.json"
    spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")

    core_ns = {
        "cp": "http://schemas.openxmlformats.org/package/2006/metadata/core-properties",
        "dc": "http://purl.org/dc/elements/1.1/",
    }

    for label, extra_args in (
        ("flag", ["--anonymous"]),
        ("mode", ["--submission-mode", "anonymous"]),
    ):
        out_anon = tmp / f"anon_{label}.pptx"
        proc = subprocess.run(
            [sys.executable, str(BUILD_SCRIPT), "--spec", str(spec_path), "--out", str(out_anon), *extra_args, "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        assert proc.returncode == 0, f"anon build ({label}) failed:\n{proc.stdout}\n{proc.stderr}"
        with zipfile.ZipFile(out_anon, "r") as zf:
            core_raw = zf.read("docProps/core.xml").decode("utf-8")
        assert "张三" not in core_raw, f"real author leaked into core.xml ({label}): {core_raw}"
        core_root = ET.fromstring(core_raw)
        creator_el = core_root.find(".//dc:creator", core_ns)
        lmb_el = core_root.find(".//cp:lastModifiedBy", core_ns)
        assert not (creator_el is not None and (creator_el.text or "").strip()), core_raw
        assert not (lmb_el is not None and (lmb_el.text or "").strip()), core_raw

    out_id = tmp / "identified.pptx"
    proc_id = subprocess.run(
        [sys.executable, str(BUILD_SCRIPT), "--spec", str(spec_path), "--out", str(out_id), "--submission-mode", "identified", "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc_id.returncode == 0, f"identified build failed:\n{proc_id.stdout}\n{proc_id.stderr}"
    with zipfile.ZipFile(out_id, "r") as zf:
        id_core_raw = zf.read("docProps/core.xml").decode("utf-8")
    assert "张三" in id_core_raw, id_core_raw


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="nwafu-build-pptx-") as tmp_dir:
        tmp = Path(tmp_dir)
        test_sample_defense_deck(tmp)
        test_legacy_takeaway_ignored_and_no_empty_placeholder(tmp)
        test_embedded_png_and_jpeg_parser(tmp)
        test_image_object_contract_and_hidden_dir(tmp)
        test_workspace_asset_resolution_beats_cwd(tmp)
        test_atomic_candidate_commit_preserves_previous_output(tmp)
        test_anonymous_build_strips_core_creator_metadata(tmp)
    print("OK: sample 9-slide deck, closing banner, legacy compatibility, embedded PNG/JPEG, image object contract, workspace asset resolution, atomic candidate commit, anonymous metadata stripping, XML escaping, and auto-audit tests passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
