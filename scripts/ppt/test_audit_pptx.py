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


def make_text_shape(
    x: int,
    y: int,
    cx: int,
    cy: int,
    text: str,
    *,
    name: str = "TextBox",
    sz_pt: float | None = None,
    latin_font: str = "Microsoft YaHei",
) -> str:
    rpr = (
        f'<a:rPr lang="zh-CN" sz="{int(round(sz_pt * 100))}"><a:latin typeface="{latin_font}"/></a:rPr>'
        if sz_pt is not None
        else ""
    )
    return f"""
    <p:sp>
      <p:nvSpPr><p:cNvPr id="2" name="{name}"/></p:nvSpPr>
      <p:spPr>
        <a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>
      </p:spPr>
      <p:txBody><a:p><a:r>{rpr}<a:t>{text}</a:t></a:r></a:p></p:txBody>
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
    profile: str | None = None,
    anonymous: bool = False,
) -> tuple[int, dict]:
    cmd = [sys.executable, str(AUDIT_SCRIPT), str(pptx_path), "--json"]
    if json_out is not None:
        cmd.append(str(json_out))
    cmd.extend(["--fail-on", fail_on])
    if expected_minutes is not None:
        cmd.extend(["--expected-minutes", str(expected_minutes)])
    if profile is not None:
        cmd.extend(["--profile", profile])
    if anonymous:
        cmd.append("--anonymous")
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if json_out is not None:
        data = json.loads(json_out.read_text(encoding="utf-8"))
    else:
        assert not proc.stdout.startswith("# PPTX Quality Audit"), proc.stdout[:120]
        data = json.loads(proc.stdout)
    return proc.returncode, data


def test_clean_deck(tmp: Path) -> None:
    clean_slide = make_slide_xml(
        make_text_shape(500000, 400000, 10000000, 800000, "选课表拆分后满足第三范式", sz_pt=26.0)
        + make_pic_shape(500000, 1500000, 6800000, 4000000)
        + make_text_shape(10200000, 6440000, 1400000, 290000, "1 / 1", name="FooterPageNum", sz_pt=12.0)
    )
    clean_note = make_notes_xml(
        "这一页说明逻辑设计结果。学生和课程之间是多对多关系，拆出选课表后消除了数据冗余。下面看 Oracle 19c 里的约束和触发器实现。" * 18,
        1,
    )
    pptx = tmp / "clean.pptx"
    json_out = tmp / "clean.json"
    build_pptx(pptx, [clean_slide], [clean_note])

    rc, data = run_audit(pptx, json_out, expected_minutes=5.0, fail_on="high")
    assert rc == 0, f"expected rc=0, got {rc}: {data}"
    assert data["slide_count"] == 1
    assert data["notes_count"] == 1
    assert data["media_count"] == 1
    assert data["finding_counts"] == {"high": 0, "medium": 0, "low": 0}, data["findings"]
    assert 4.0 <= data["estimated_speaking_minutes"] <= 5.8, data["estimated_speaking_minutes"]

    rc_std, data_std = run_audit(pptx, None, expected_minutes=5.0, fail_on="high")
    assert rc_std == 0, f"expected rc=0, got {rc_std}: {data_std}"
    assert data_std == data


def test_defective_deck(tmp: Path) -> None:
    bad_slide = make_slide_xml(
        make_text_shape(11800000, 400000, 900000, 800000, "随着信息技术发展，本系统全面赋能校园管理", sz_pt=16.0)
        + make_text_shape(11800000 + 50000, 1400000, 1000000, 600000, "x", sz_pt=16.0)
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
    assert "banned_buzzword" in codes, codes
    assert "ai_template_phrase" in codes, codes
    assert "alignment_near_miss" in codes, codes
    assert "notes_too_short" in codes, codes

    sources = [item["message"] for item in data["findings"] if item["code"] == "ai_template_phrase"]
    assert any("in slide:" in msg for msg in sources), sources
    assert any("in speaker_note:" in msg for msg in sources), sources


def test_high_blockers_leaks_meta_buzzwords_fonts(tmp: Path) -> None:
    slide = make_slide_xml(
        make_text_shape(500000, 400000, 5000000, 600000, "建议用时 30 s 本页要点 待补截图 TODO", sz_pt=16.0)
        + make_text_shape(500000, 1100000, 5000000, 600000, "痛点 01：业务约束须下沉库内形成闭环抓手", sz_pt=16.0)
        + make_text_shape(500000, 1800000, 5000000, 600000, "运行 check_artifacts.py 和 package_sql.py 校验 SSOT", sz_pt=16.0)
        + make_text_shape(500000, 2500000, 5000000, 400000, "字太小了后排看不清", name="TinyText", sz_pt=10.5)
        + make_text_shape(500000, 3000000, 5000000, 400000, "稍微偏小需要提醒", name="SmallText", sz_pt=13.0)
        + make_text_shape(500000, 3500000, 5000000, 600000, "SELECT * FROM t_user;", name="CodeBody", sz_pt=9.5, latin_font="Consolas")
    )
    note = make_notes_xml("这里参考了 Typst 与 qu-ai-wei 的 Skill Agent 工作流以及 deck.json", 1)
    pptx = tmp / "blockers.pptx"
    build_pptx(pptx, [slide], [note])

    rc, data = run_audit(pptx, None, fail_on="high")
    assert rc == 1, f"expected rc=1, got {rc}"

    by_code_sev = {(f["code"], f["severity"]) for f in data["findings"]}
    assert ("slide_meta_junk", "high") in by_code_sev, data["findings"]
    assert ("banned_buzzword", "high") in by_code_sev, data["findings"]
    assert ("internal_artifact_leak", "high") in by_code_sev, data["findings"]
    assert ("tiny_body_font", "high") in by_code_sev, data["findings"]
    assert ("small_body_font", "medium") in by_code_sev, data["findings"]
    assert ("tiny_code_font", "high") in by_code_sev, data["findings"]

    msgs = [f["message"] for f in data["findings"] if f["code"] == "internal_artifact_leak"]
    assert any("speaker_note" in m and "Typst" in m for m in msgs), msgs
    assert any("speaker_note" in m and "qu-ai-wei" in m for m in msgs), msgs
    assert any("speaker_note" in m and "Skill" in m for m in msgs), msgs
    assert any("speaker_note" in m and "Agent" in m for m in msgs), msgs
    assert any("speaker_note" in m and ".json" in m for m in msgs), msgs
    assert any("slide" in m and "check_artifacts" in m for m in msgs), msgs
    assert any("slide" in m and "package_sql" in m for m in msgs), msgs
    assert any("slide" in m and "SSOT" in m for m in msgs), msgs


def test_meta_craft_brag_blocker(tmp: Path) -> None:
    slide = make_slide_xml(
        make_text_shape(500000, 400000, 9000000, 600000, "画图规范：采用双竖线减少跨线交叉，字典同源一致并导出五表 Excel", sz_pt=16.0)
        + make_text_shape(500000, 1200000, 9000000, 600000, "同时提供双编码与 GBK 镜像，正文使用三线表排版", sz_pt=16.0)
    )
    note = make_notes_xml("这里用双竖线减少跨线交叉，并采用同源字典导出五表 Excel。", 1)
    pptx = tmp / "meta_brag.pptx"
    build_pptx(pptx, [slide], [note])

    rc, data = run_audit(pptx, None, fail_on="high")
    assert rc == 1, f"expected rc=1 for meta_craft_brag, got {rc}"
    brags = [f for f in data["findings"] if f["code"] == "meta_craft_brag" and f["severity"] == "high"]
    assert brags, data["findings"]
    msgs = [f["message"] for f in brags]
    for phrase in ("减少跨线交叉", "双竖线", "画图规范", "同源一致", "同源字典", "导出五表", "五表 Excel", "双编码", "GBK 镜像", "三线表排版"):
        assert any(phrase in m for m in msgs), f"missing {phrase} in {msgs}"
    assert any("in slide:" in m for m in msgs), msgs
    assert any("in speaker_note:" in m for m in msgs), msgs


def test_r2_qa_cheatsheet_template_prompt_and_number_mismatch(tmp: Path) -> None:
    s1 = make_slide_xml(
        make_text_shape(500000, 400000, 9000000, 600000, "系统含 11 个数据存储和 13 个联系", sz_pt=18.0)
        + make_text_shape(500000, 1200000, 9000000, 600000, "连库实跑后可换 PL/SQL Developer 截图", sz_pt=16.0)
        + make_text_shape(500000, 2000000, 9000000, 600000, "常见提问准备：Q/A 小抄", sz_pt=16.0)
    )
    # Speaker notes mentioning Q&A prep should NOT trigger slide_qa_cheatsheet,
    # but mismatched counts (10 vs 11, 11 vs 13) MUST trigger slide_note_number_mismatch.
    n1 = make_notes_xml("这里展示 10 个数据存储和 11 个联系。常见提问准备：若老师问为什么拆表，按 3NF 回答。", 1)
    # Also verify contained card/text inset does NOT emit false alignment_near_miss
    s2 = make_slide_xml(
        make_text_shape(500000, 1000000, 5000000, 3000000, "", name="CardBg1", sz_pt=16.0)
        + make_text_shape(550000, 1050000, 4900000, 2900000, "卡片正文对齐", name="CardText1", sz_pt=16.0)
    )
    n2 = make_notes_xml("这一页结构清晰，无数字矛盾。", 2)

    pptx = tmp / "r2_checks.pptx"
    build_pptx(pptx, [s1, s2], [n1, n2])
    rc, data = run_audit(pptx, None, fail_on="high")
    assert rc == 1, f"expected rc=1, got {rc}"

    s1_findings = [f for f in data["findings"] if f["slide"] == 1]
    s1_codes = {f["code"] for f in s1_findings}
    assert "slide_meta_junk" in s1_codes, s1_findings
    assert "slide_qa_cheatsheet" in s1_codes, s1_findings
    # Ensure slide_qa_cheatsheet only flagged slide, never speaker_note
    qa_msgs = [f["message"] for f in s1_findings if f["code"] == "slide_qa_cheatsheet"]
    assert qa_msgs and all("in slide:" in m for m in qa_msgs), qa_msgs

    num_msgs = [f["message"] for f in s1_findings if f["code"] == "slide_note_number_mismatch"]
    assert any("数据存储" in m and "11" in m and "10" in m for m in num_msgs), num_msgs
    assert any("联系" in m and "13" in m and "11" in m for m in num_msgs), num_msgs

    s2_align = [f for f in data["findings"] if f["slide"] == 2 and f["code"] == "alignment_near_miss"]
    assert not s2_align, f"false-positive alignment_near_miss on inset card text: {s2_align}"


def test_context_aware_dev_trace_vs_domain_topics(tmp: Path) -> None:
    # Legitimate business topics MUST NOT trigger false-positive leaks or meta_junk
    domain_slide = make_slide_xml(
        make_text_shape(500000, 400000, 10000000, 800000, "智能 Agent 服务管理系统", sz_pt=26.0)
        + make_text_shape(500000, 1400000, 10000000, 600000, "模块一：高校学生技能 Skill 认证与能力评价", sz_pt=18.0)
        + make_text_shape(500000, 2200000, 10000000, 600000, "模块二：任务管理系统 TODO 状态与图书馆座位占位预约", sz_pt=18.0)
        + make_pic_shape(500000, 3100000, 6800000, 3000000)
        + make_text_shape(10200000, 6440000, 1400000, 290000, "1 / 1", name="FooterPageNum", sz_pt=12.0)
    )
    domain_note = make_notes_xml(
        "本课题是智能 Agent 服务管理系统，同时支持学生技能 Skill 认证、任务 TODO 状态流转和图书馆座位占位预约超时释放。",
        1,
    )
    domain_pptx = tmp / "domain_clean.pptx"
    build_pptx(domain_pptx, [domain_slide], [domain_note])
    rc, data = run_audit(domain_pptx, None, fail_on="high")
    assert rc == 0, f"False positive on legitimate domain topics: {data['findings']}"
    assert data["finding_counts"]["high"] == 0, data["findings"]

    # Explicit dev/template traces MUST still be blocked at high severity
    leak_slide = make_slide_xml(
        make_text_shape(500000, 400000, 10000000, 600000, "运行 scripts/check_artifacts.py 输出 0 error(s) 0 warning(s)", sz_pt=16.0)
        + make_text_shape(500000, 1100000, 10000000, 600000, "QA Overall: PASS high=0，基于本 Skill 与 AI Agent Skill", sz_pt=16.0)
        + make_text_shape(500000, 1800000, 10000000, 600000, "此处占位 占位图 [TODO] TODO: 替换为真实截图", sz_pt=16.0)
        + make_text_shape(500000, 2500000, 10000000, 600000, "使用 Typst 编译并由 nwafu-db-practicum SKILL.md 驱动", sz_pt=16.0)
    )
    leak_note = make_notes_xml("讲稿测试", 1)
    leak_pptx = tmp / "real_leaks.pptx"
    build_pptx(leak_pptx, [leak_slide], [leak_note])
    rc2, data2 = run_audit(leak_pptx, None, fail_on="high")
    assert rc2 == 1, f"Expected rc=1 on real leaks, got {rc2}"
    msgs = [f["message"] for f in data2["findings"] if f["severity"] == "high"]
    for needle in (
        "scripts/",
        ".py",
        "check_artifacts",
        "0 error(s)",
        "0 warning(s)",
        "Overall: PASS",
        "high=0",
        "AI Agent Skill",
        "模板占位批注",
        "TODO 模板标记",
        "可换/替换截图提示",
        "Typst",
        "nwafu-db-practicum",
        "SKILL.md",
    ):
        assert any(needle in m for m in msgs), f"Missing expected leak detection {needle!r} in {msgs}"


def test_unfilled_template_field_profiles_and_anonymous(tmp: Path) -> None:
    """T66/T68: draft logs low hints; release blocks as high; --anonymous allows anonymous decks."""
    slide = make_slide_xml(
        make_text_shape(500000, 400000, 10000000, 600000, "汇报人：姓名 · 班级 / 学号", sz_pt=18.0)
        + make_text_shape(500000, 1200000, 10000000, 600000, "指导教师：教师姓名", sz_pt=18.0)
        + make_text_shape(500000, 2000000, 10000000, 600000, "模板变量：{{student_name}}  学号：202XXXXXXX / XXXXXXXX", sz_pt=16.0)
        + make_pic_shape(500000, 2900000, 6800000, 3200000)
        + make_text_shape(10200000, 6440000, 1400000, 290000, "1 / 1", name="FooterPageNum", sz_pt=12.0)
    )
    note = make_notes_xml("各位老师好，这是课程实践汇报。", 1)
    pptx = tmp / "template_fields.pptx"
    build_pptx(pptx, [slide], [note])

    # draft (default): low hints, does NOT block fail-on=high
    rc_draft, data_draft = run_audit(pptx, None, fail_on="high", profile="draft")
    assert rc_draft == 0, f"draft profile must not block on placeholders: {data_draft['findings']}"
    draft_fields = [f for f in data_draft["findings"] if f["code"] == "unfilled_template_field"]
    assert len(draft_fields) >= 4, draft_fields
    assert all(f["severity"] == "low" for f in draft_fields), draft_fields
    assert data_draft["profile"] == "draft"
    assert data_draft["anonymous"] is False

    # T66 release: high blockers, exits 1
    rc_rel, data_rel = run_audit(pptx, None, fail_on="high", profile="release")
    assert rc_rel == 1, f"release profile must block unfilled placeholders: {data_rel['findings']}"
    rel_fields = [f for f in data_rel["findings"] if f["code"] == "unfilled_template_field"]
    assert all(f["severity"] == "high" for f in rel_fields), rel_fields
    msgs = " ".join(f["message"] for f in rel_fields)
    for label in ("姓名 · 班级 / 学号", "教师姓名", "{{...}}", "XXXXXXXX"):
        assert label in msgs, f"missing {label!r} in {msgs}"

    # T68 release + --anonymous: passes cleanly without false-positive missing name/ID
    rc_anon, data_anon = run_audit(pptx, None, fail_on="high", profile="release", anonymous=True)
    assert rc_anon == 0, f"--anonymous should allow release submission: {data_anon['findings']}"
    anon_fields = [f for f in data_anon["findings"] if f["code"] == "unfilled_template_field"]
    assert not anon_fields, f"unexpected unfilled_template_field under --anonymous: {anon_fields}"
    assert data_anon["anonymous"] is True


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="nwafu-ppt-audit-") as tmp_dir:
        tmp = Path(tmp_dir)
        test_clean_deck(tmp)
        test_defective_deck(tmp)
        test_high_blockers_leaks_meta_buzzwords_fonts(tmp)
        test_meta_craft_brag_blocker(tmp)
        test_r2_qa_cheatsheet_template_prompt_and_number_mismatch(tmp)
        test_context_aware_dev_trace_vs_domain_topics(tmp)
        test_unfilled_template_field_profiles_and_anonymous(tmp)
    print("OK: clean, defective, anti-leak, meta-junk, meta-craft-brag, buzzword, font-size, Q/A, consistency, context-aware, and profile/anonymous audit self-tests passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
