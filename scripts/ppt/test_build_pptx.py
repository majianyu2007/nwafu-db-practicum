#!/usr/bin/env python3
"""End-to-end tests for scripts/ppt/build_pptx.py (pure Python 3 stdlib)."""

from __future__ import annotations

import json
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
        b"\xff\xd8"  # SOI
        b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        b"\xff\xc0" + struct.pack(">H", len(sof0_payload) + 2) + sof0_payload
        + b"\xff\xd9"  # EOI
    )


def validate_ooxml_package(pptx_path: Path, expected_slides: int, expected_notes: int, expected_media: int) -> None:
    """Verify ZIP integrity, XML well-formedness, Content_Types coverage, and rel targets."""
    assert pptx_path.exists() and pptx_path.stat().st_size > 0
    with zipfile.ZipFile(pptx_path, "r") as zf:
        bad = zf.testzip()
        assert bad is None, f"Corrupt ZIP entry: {bad}"
        names = set(zf.namelist())

        # 1. Every XML / .rels file must parse cleanly
        for name in sorted(names):
            if name.endswith(".xml") or name.endswith(".rels"):
                ET.fromstring(zf.read(name))

        # 2. Required core parts exist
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

        # 3. Slide / note / media counts
        slides = sorted(n for n in names if n.startswith("ppt/slides/slide") and n.endswith(".xml"))
        notes = sorted(n for n in names if n.startswith("ppt/notesSlides/notesSlide") and n.endswith(".xml"))
        media = sorted(n for n in names if n.startswith("ppt/media/"))
        assert len(slides) == expected_slides, f"expected {expected_slides} slides, got {len(slides)}"
        assert len(notes) == expected_notes, f"expected {expected_notes} notes, got {len(notes)}"
        assert len(media) == expected_media, f"expected {expected_media} media, got {len(media)}"

        # 4. Every relationship target exists inside the package
        for rel_file in sorted(n for n in names if n.endswith(".rels")):
            root = ET.fromstring(zf.read(rel_file))
            if rel_file == "_rels/.rels":
                base_dir = ""
            else:
                # e.g. ppt/slides/_rels/slide1.xml.rels -> ppt/slides
                base_dir = posixpath.dirname(posixpath.dirname(rel_file))
            for rel in root.findall("r:Relationship", RELS_NS):
                if rel.get("TargetMode") == "External":
                    continue
                target = rel.get("Target", "")
                assert target, f"Empty target in {rel_file}"
                if target.startswith("/"):
                    resolved = target.lstrip("/")
                else:
                    resolved = posixpath.normpath(posixpath.join(base_dir, target))
                assert resolved in names, f"Broken relationship in {rel_file}: {target} -> {resolved}"

        # 5. [Content_Types].xml covers every slide, notesSlide, and media extension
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
        check=False,
    )
    assert proc.returncode == 0, f"build_pptx failed ({proc.returncode}):\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"
    summary = json.loads(proc.stdout)
    assert summary["slide_count"] == 8, summary
    assert summary["notes_count"] == 8, summary
    assert summary["media_count"] == 0, summary
    assert summary["audit"]["finding_counts"] == {"high": 0, "medium": 0, "low": 0}, summary["audit"]["findings"]

    validate_ooxml_package(out, expected_slides=8, expected_notes=8, expected_media=0)

    # Run standalone audit CLI explicitly with --expected-minutes 5 --fail-on medium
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
        check=False,
    )
    assert audit_proc.returncode == 0, f"audit failed:\n{audit_proc.stdout}\n{audit_proc.stderr}"
    audit_data = json.loads(audit_json.read_text(encoding="utf-8"))
    assert audit_data["finding_counts"]["high"] == 0, audit_data["findings"]
    assert audit_data["finding_counts"]["medium"] == 0, audit_data["findings"]
    assert 3.5 <= audit_data["estimated_speaking_minutes"] <= 5.75, audit_data["estimated_speaking_minutes"]


def test_embedded_png_and_jpeg_parser(tmp: Path) -> None:
    # Verify pure stdlib PNG + JPEG header parser directly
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

    # Build a deck embedding the real synthetic PNG inside a two_col slide + SQL special chars (<>&')
    spec = {
        "title": "含插图与转义字符测试",
        "expected_minutes": 1,
        "slides": [
            {
                "type": "two_col",
                "kicker": "测试 · 嵌入 PNG",
                "title": "全局 E-R 图原生嵌入与等比缩放",
                "bullets": [
                    "PNG 宽高由纯标准库解析",
                    "居中放置且不写入 srcRect 裁剪",
                ],
                "image": str(png_path.name),
                "caption": "图 1：合成 640x360 PNG 测试图",
                "seconds": 30,
                "notes": "这一页测试在纯标准库环境下嵌入真实 PNG 图片，并按宽高比等比缩放，同时确认没有触发任何裁剪警告或越界问题。" * 2,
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
                "notes": "这一页验证 SQL 片段包含小于号、大于号、与符号和单引号时，生成的幻灯片 XML 依然能够被标准解析器无错读取。" * 2,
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
        check=False,
    )
    assert proc.returncode == 0, f"img deck build failed:\n{proc.stdout}\n{proc.stderr}"
    summary = json.loads(proc.stdout)
    assert summary["media_count"] == 1, summary
    assert summary["audit"]["finding_counts"]["high"] == 0, summary["audit"]["findings"]
    assert summary["audit"]["finding_counts"]["medium"] == 0, summary["audit"]["findings"]

    validate_ooxml_package(out_pptx, expected_slides=2, expected_notes=2, expected_media=1)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="nwafu-build-pptx-") as tmp_dir:
        tmp = Path(tmp_dir)
        test_sample_defense_deck(tmp)
        test_embedded_png_and_jpeg_parser(tmp)
    print("OK: sample 8-slide deck, OOXML integrity, embedded PNG/JPEG parsing, XML escaping, and auto-audit tests passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
