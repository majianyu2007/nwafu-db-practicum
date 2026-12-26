#!/usr/bin/env python3
"""Self-test for scripts/ppt/audit_pptx_quality.py (pure Python 3 stdlib)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
AUDIT_SCRIPT = SCRIPT_DIR / "audit_pptx_quality.py"

PRESENTATION_XML = """<?xml version="1.0" encoding="UTF-8"?>
<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">
  <p:sldSz cx="12192000" cy="6858000"/>
</p:presentation>
"""


def make_text_shape(x: int, y: int, cx: int, cy: int, text: str) -> str:
    return f"""
    <p:sp>
      <p:spPr>
        <a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>
      </p:spPr>
      <p:txBody><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:txBody>
    </p:sp>"""


def make_pic_shape(x: int, y: int, cx: int, cy: int, crop_b: int = 0) -> str:
    src_rect = f'<a:srcRect l="0" r="0" t="0" b="{crop_b}"/>' if crop_b else ""
    return f"""
    <p:pic>
      <p:blipFill>{src_rect}</p:blipFill>
      <p:spPr>
        <a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>
      </p:spPr>
    </p:pic>"""


def make_slide_xml(shapes_xml: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
       xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
  <p:cSld><p:spTree>{shapes_xml}</p:spTree></p:cSld>
</p:sld>
"""


def make_notes_xml(text: str, slide_num: int) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
         xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
  <p:cSld><p:spTree>
    <p:sp>
      <p:nvSpPr><p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr>
      <p:txBody><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:txBody>
    </p:sp>
    <p:sp>
      <p:nvSpPr><p:nvPr><p:ph type="sldNum" idx="10"/></p:nvPr></p:nvSpPr>
      <p:txBody><a:p><a:r><a:t>{slide_num}</a:t></a:r></a:p></p:txBody>
    </p:sp>
  </p:spTree></p:cSld>
</p:notes>
"""


def build_pptx(target: Path, slides: list[str], notes: list[str]) -> None:
    with zipfile.ZipFile(target, "w") as zf:
        zf.writestr("ppt/presentation.xml", PRESENTATION_XML)
        for idx, xml in enumerate(slides, start=1):
            zf.writestr(f"ppt/slides/slide{idx}.xml", xml)
        for idx, xml in enumerate(notes, start=1):
            zf.writestr(f"ppt/notesSlides/notesSlide{idx}.xml", xml)
        zf.writestr("ppt/media/image1.png", b"PNG")


def run_audit(
    pptx_path: Path,
    json_out: Path | None = None,
    expected_minutes: float | None = None,
    fail_on: str = "high",
) -> tuple[int, dict]:
    cmd = [sys.executable, str(AUDIT_SCRIPT), str(pptx_path), "--json"]
    if json_out is not None:
        cmd.append(str(json_out))
    cmd.extend(["--fail-on", fail_on])
    if expected_minutes is not None:
        cmd.extend(["--expected-minutes", str(expected_minutes)])
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if json_out is not None:
        data = json.loads(json_out.read_text(encoding="utf-8"))
    else:
        assert not proc.stdout.startswith("# PPTX Quality Audit"), proc.stdout[:120]
        data = json.loads(proc.stdout)
    return proc.returncode, data


def test_clean_deck(tmp: Path) -> None:
    clean_slide = make_slide_xml(
        make_text_shape(500000, 400000, 10000000, 800000, "选课表拆分后满足第三范式")
        + make_pic_shape(500000, 1500000, 6800000, 4000000)
    )
    clean_note = make_notes_xml(
        "这一页说明逻辑设计结果。学生和课程之间是多对多联系，拆出选课表后消除了数据冗余。下面看 Oracle 19c 里的约束和触发器实现。" * 18,
        1,
    )
    pptx = tmp / "clean.pptx"
    json_out = tmp / "clean.json"
    build_pptx(pptx, [clean_slide], [clean_note])

    # File-output mode: --json <path>
    rc, data = run_audit(pptx, json_out, expected_minutes=5.0, fail_on="high")
    assert rc == 0, f"expected rc=0, got {rc}: {data}"
    assert data["slide_count"] == 1
    assert data["notes_count"] == 1
    assert data["media_count"] == 1
    assert data["finding_counts"] == {"high": 0, "medium": 0, "low": 0}, data["findings"]
    assert 4.0 <= data["estimated_speaking_minutes"] <= 5.8, data["estimated_speaking_minutes"]

    # Bare --json stdout mode
    rc_std, data_std = run_audit(pptx, None, expected_minutes=5.0, fail_on="high")
    assert rc_std == 0, f"expected rc=0, got {rc_std}: {data_std}"
    assert data_std == data


def test_defective_deck(tmp: Path) -> None:
    bad_slide = make_slide_xml(
        make_text_shape(11800000, 400000, 900000, 800000, "随着信息技术发展，本系统全面赋能校园管理")
        + make_text_shape(11800000 + 50000, 1400000, 1000000, 600000, "x")
        + make_pic_shape(500000, 1500000, 1000000, 800000, crop_b=30000)
    )
    bad_note = make_notes_xml("值得注意的是，这不仅提升了效率，更奠定了坚实基础。" * 3, 1)
    pptx = tmp / "bad.pptx"
    json_out = tmp / "bad.json"
    build_pptx(pptx, [bad_slide], [bad_note])

    rc, data = run_audit(pptx, json_out, expected_minutes=5.0, fail_on="high")
    assert rc == 1, f"expected rc=1 on high severity, got {rc}"
    codes = {item["code"] for item in data["findings"]}
    assert "shape_out_of_bounds" in codes, codes
    assert "image_crop_applied" in codes, codes
    assert "small_evidence_image" in codes, codes
    assert "ai_template_phrase" in codes, codes
    assert "alignment_near_miss" in codes, codes
    assert "notes_too_short" in codes, codes

    sources = [item["message"] for item in data["findings"] if item["code"] == "ai_template_phrase"]
    assert any("in slide:" in msg for msg in sources), sources
    assert any("in speaker_note:" in msg for msg in sources), sources


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="nwafu-ppt-audit-") as tmp_dir:
        tmp = Path(tmp_dir)
        test_clean_deck(tmp)
        test_defective_deck(tmp)
    print("OK: clean and defective PPTX audit self-tests passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
