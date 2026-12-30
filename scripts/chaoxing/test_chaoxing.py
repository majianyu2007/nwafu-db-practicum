#!/usr/bin/env python3
"""Unit tests for pure-HTTP Chaoxing client & CLI helpers (offline, zero PII)."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
import unittest
import urllib.parse
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from client import (  # noqa: E402
    ChaoxingClient,
    _parse_situational_url_params,
    build_clean_ai_practice_url,
    build_insert_attach_html,
    format_human_size,
    lint_student_chat_text,
    multipart_encode,
    parse_dowork_html,
    parse_evaluate_stream_sse,
    parse_scene_chat_sse,
    strip_markdown_for_chat,
)


class ChaoxingPureHttpTests(unittest.TestCase):
    def test_parse_scene_chat_sse(self) -> None:
        raw = (
            'data: {"content":"你好，"}\n\n'
            'data: {"content":"请先确认选题。"}\n\n'
            'data: {"type":"conversation.search.result","items":[1]}\n\n'
            'data: plain-tail\n\n'
            'data: [DONE]\n\n'
        )
        res = parse_scene_chat_sse(raw)
        self.assertEqual(res["reply"], "你好，请先确认选题。plain-tail")
        self.assertEqual(len(res["search_events"]), 1)
        self.assertEqual(res["event_count"], 5)

    def test_parse_evaluate_stream_sse(self) -> None:
        raw = (
            "event: status\n"
            "data: scoring\n\n"
            "event: message\n"
            'data: {"totalScore":88,'
            "\n\n"
            "event: message\n"
            'data: "points":["需求完整"]}\n\n'
        )
        res = parse_evaluate_stream_sse(raw)
        self.assertEqual(res["score"], 88)
        self.assertEqual(res["statuses"], ["scoring"])
        self.assertEqual(res["result"], {"totalScore": 88, "points": ["需求完整"]})

        replaced = (
            "event: message\ndata: partial\n\n"
            'event: result_replace\ndata: {"aiScore":91}\n\n'
        )
        res2 = parse_evaluate_stream_sse(replaced)
        self.assertEqual(res2["score"], 91)

    def test_parse_evaluate_stream_sse_live_text_frames(self) -> None:
        raw = (
            'data:{"type":"text","content":""}\n\n'
            'data:{"type":"text","content":"{\\"points\\":[{\\"name\\":\\"完成度\\",\\"score\\":28}],\\"totalScore\\":91,"}\n\n'
            'data:{"type":"text","content":"\\"summary\\":\\"表现优异\\"}"}\n\n'
            'data:{"type":"text","content":""}\n\n'
        )
        res = parse_evaluate_stream_sse(raw)
        self.assertEqual(res["score"], 91)
        self.assertIsInstance(res["result"], dict)
        self.assertEqual(res["result"]["summary"], "表现优异")
        self.assertEqual(res["result"]["points"][0]["score"], 28)

        # Also handle markdown-fenced JSON inside wrapped text frames
        fenced = (
            'data:{"type":"text","content":"```json\\n{\\"totalScore\\":86,\\"summary\\":\\"良好\\"}\\n```"}\n\n'
        )
        res_fenced = parse_evaluate_stream_sse(fenced)
        self.assertEqual(res_fenced["score"], 86)

    def test_clean_ai_practice_url_and_redacted_cpi_recovery(self) -> None:
        clean = build_clean_ai_practice_url("1001", "2002", "pub-123")
        self.assertEqual(
            clean,
            "https://mooc2-ans.chaoxing.com/ai-evaluate/v2/answer?courseid=1001&clazzid=2002&publishRelationUuid=pub-123",
        )
        self.assertNotIn("cpi=", clean)

        parsed = _parse_situational_url_params(
            "https://mooc2-ans.chaoxing.com/ai-evaluate/v2/answer"
            "?courseid=1001&clazzid=2002&cpi=[REDACTED]&publishRelationUuid=pub-123"
        )
        self.assertEqual(parsed["cpi"], "")
        self.assertEqual(parsed["clean_url"], clean)

    def test_get_plan_study_url(self) -> None:
        client = ChaoxingClient()
        captured: dict[str, str] = {}

        def fake_req(url: str, *, method: str = "GET", referer: str, data=None, extra_headers=None):
            captured["url"] = url
            captured["method"] = method
            captured["referer"] = referer
            return {
                "code": 200,
                "result": True,
                "message": "success",
                "data": {
                    "url": "http://mooc2-ans.chaoxing.com/ai-evaluate/v2/answer?courseid=1001&clazzid=2002&cpi=999&publishRelationUuid=pub-xyz&__from=taskEngine"
                },
            }

        client._request_json_get_or_post = fake_req  # type: ignore[method-assign]
        res = client.get_plan_study_url("enc-tu", "enc-plan")
        self.assertTrue(res["ok"])
        self.assertEqual(captured["method"], "POST")
        self.assertIn("encryptPlanId=enc-plan", captured["url"])
        self.assertIn("encryTaskUserId=enc-tu", captured["url"])
        self.assertIn("studyJumpType=0", captured["url"])
        self.assertIn("isInterface=false", captured["url"])
        self.assertTrue(res["url"].startswith("https://mooc2-ans.chaoxing.com/ai-evaluate/v2/answer"))
        self.assertIn("publishRelationUuid=pub-xyz", res["url"])

    def test_multipart_encode(self) -> None:
        body, ctype = multipart_encode("upfile", "demo.xlsx", b"PK\x03\x04test", "application/octet-stream")
        self.assertTrue(ctype.startswith("multipart/form-data; boundary="))
        boundary = ctype.split("boundary=", 1)[1].encode("ascii")
        self.assertIn(b'name="upfile"; filename="demo.xlsx"', body)
        self.assertIn(b"PK\x03\x04test", body)
        self.assertTrue(body.endswith(b"--" + boundary + b"--\r\n"))

    def test_insert_attach_html_matches_uploadcommon(self) -> None:
        html = build_insert_attach_html("abc123", "数据流程图.edx", ".edx", format_human_size(2048))
        self.assertIn('src="/ananas/common-modules/attachment/insertCloud.html"', html)
        self.assertIn('objectid="abc123"', html)
        self.assertIn('filename="数据流程图.edx"', html)
        self.assertIn('filetype="edx"', html)
        self.assertIn('filesize="2.00K"', html)
        import re

        m = re.search(r'\bname="([^"]+)"', html)
        self.assertIsNotNone(m)
        decoded = urllib.parse.unquote(base64.b64decode(m.group(1)).decode("ascii"))
        self.assertEqual(
            json.loads(decoded),
            {"objectid": "abc123", "name": "数据流程图.edx", "type": "edx", "size": "2.00K"},
        )

    def test_parse_dowork_html(self) -> None:
        sample = """
        <html><head><title>作业作答</title></head><body>
        <form id="submitForm" action="/mooc-ans/work/addStudentWorkNewWeb?token=t1" method="post">
          <input type="hidden" id="courseId" name="courseId" value="1001" />
          <input type="hidden" id="classId" name="classId" value="2002" />
          <input type="hidden" id="uploadEnc" value="uenc" />
          <input type="hidden" id="uploadTimeStamp" value="1700000000000" />
          <input type="hidden" id="userId" value="3003" />
          <input type="hidden" id="answertype999" name="answertype999" value="4" />
          <div id="fanyaMarking" class="fanyaMarking TiMu">
            <div id="question999" class="questionLi singleQuesId" typename="简答题" data="999">
              <h3 class="mark_name">请上传两个源文件</h3>
              <textarea id="answer999" name="answer999">&lt;iframe class="attach-iframe" objectid="oid1" filename="dfd.edx" filetype="edx" filesize="12K"&gt;&lt;/iframe&gt;</textarea>
            </div>
          </div>
          <a onclick="saveWork();">暂时保存</a>
          <a onclick="submitValidate();">提交</a>
        </form></body></html>
        """
        parsed = parse_dowork_html(sample, url="https://mooc1.chaoxing.com/mooc-ans/mooc2/work/dowork")
        self.assertTrue(parsed["is_dowork"])
        self.assertTrue(parsed["upload_ready"])
        self.assertTrue(parsed["has_save_draft_button"])
        self.assertTrue(parsed["has_submit_button"])
        self.assertEqual(parsed["question_count"], 1)
        q = parsed["questions"][0]
        self.assertEqual(q["qid"], "999")
        self.assertEqual(q["typename"], "简答题")
        self.assertEqual(q["answertype"], "4")
        self.assertEqual(len(q["attachments"]), 1)
        self.assertEqual(q["attachments"][0]["filename"], "dfd.edx")

    def test_parse_scene_chat_sse_live_framing(self) -> None:
        raw = (
            'data:{"type":"text","content":""}\n\n'
            'data:{"type":"text","content":"第一段，"}\n\n'
            'data:{"type":"text","content":"第二段。\\n\\n### 小结"}\n\n'
            'data:{"type":"text","content":""}\n\n'
        )
        res = parse_scene_chat_sse(raw)
        self.assertEqual(res["reply"], "第一段，第二段。\n\n### 小结")
        self.assertEqual(res["event_count"], 4)
        self.assertEqual(res["search_events"], [])

    def test_ai_practice_info_and_dialogue_init_reuse(self) -> None:
        url = (
            "https://mooc2-ans.chaoxing.com/mooc2-ans-vue/situationalDialogue"
            "?courseid=1001&clazzid=2002&publishRelationUuid=pub-uuid-demo"
        )
        client = ChaoxingClient()
        calls: list[str] = []
        state = {"answer_count": 0, "remain": 100, "record_uuid": "", "status": None}

        def fake_json(req_url: str, *, method: str = "GET", referer: str, data=None, extra_headers=None):
            calls.append(f"{method} {req_url.split('?')[0]}")
            if "answer-data-json" in req_url:
                return {"data": {"cpi": "3003", "aiEnc": "enc-demo"}}
            if "load-data" in req_url:
                return {
                    "data": {
                        "title": "示例AI实践",
                        "scene": "示例场景",
                        "aiEnc": "enc-demo",
                        "answerCount": state["answer_count"],
                        "scoreCount": 0,
                        "remainAnswerCount": state["remain"],
                        "remainScoreCount": 100,
                        "answerCountLimit": 100,
                        "sceneChatCallTimeLimit": 10,
                        "recordUuid": state["record_uuid"],
                        "answerUuid": "ans-uuid-demo" if state["record_uuid"] else "",
                        "recordStatus": state["status"],
                        "messages": (
                            [{"role": "assistant", "messageId": "m1", "content": "你好"}]
                            if state["record_uuid"]
                            else []
                        ),
                        "answerRecords": [],
                        "publishSetting": {"reachStandard": 60.0, "scoreType": 2, "notAllowPaste": 1},
                    }
                }
            if "scene-chat/models" in req_url:
                return {"data": {"mode": "platform"}}
            if "answer/init" in req_url:
                state["answer_count"] += 1
                state["remain"] -= 1
                state["record_uuid"] = "rec-uuid-demo"
                state["status"] = 0
                return {
                    "status": True,
                    "data": {
                        "recordUuid": "rec-uuid-demo",
                        "answerUuid": "ans-uuid-demo",
                        "picPreviewPrefix": "https://p.ananas.chaoxing.com/star4/",
                    },
                }
            raise AssertionError(f"Unexpected call: {method} {req_url}")

        client._request_json_get_or_post = fake_json  # type: ignore[method-assign]
        init_res = client.dialogue_init(url)
        self.assertFalse(init_res["reused_active"])
        self.assertEqual(init_res["record_uuid"], "rec-uuid-demo")
        self.assertEqual(init_res["answer_uuid"], "ans-uuid-demo")
        self.assertEqual(init_res["remain_answer_count_before"], 100)
        self.assertEqual(init_res["remain_answer_count"], 99)

        calls.clear()
        reused = client.dialogue_init(url, reuse_active=True)
        self.assertTrue(reused["reused_active"])
        self.assertEqual(reused["record_uuid"], "rec-uuid-demo")
        self.assertEqual(reused["message_count"], 1)
        self.assertFalse(any("answer/init" in c for c in calls))

        info = client.get_ai_practice_info(url)
        self.assertEqual(info["cpi"], "3003")
        self.assertEqual(info["record_uuid"], "rec-uuid-demo")
        self.assertEqual(info["record_status"], 0)
        self.assertEqual(info["message_count"], 1)
        self.assertEqual(info["scene_chat_call_time_limit"], 10)

    def test_cli_safety_gates_return_2(self) -> None:
        cli = str(SCRIPT_DIR / "cli.py")
        cases = [
            ["dialogue-init", "--url", "https://example.com/s"],
            ["dialogue-send", "--url", "https://example.com/s", "--record-uuid", "r1", "--text", "hi"],
            ["dialogue-send", "--url", "https://example.com/s", "--record-uuid", "r1", "--text", "hi", "--ack-risk"],
            ["dialogue-send", "--url", "https://example.com/s", "--record-uuid", "r1", "--text", "hi", "--auto-send"],
            ["dialogue-submit", "--url", "https://example.com/s", "--record-uuid", "r1"],
            ["dialogue-submit", "--url", "https://example.com/s", "--record-uuid", "r1", "--confirm-submit"],
            ["dowork-upload", "--url", "https://example.com/d", "--file", "a.xlsx"],
            ["dowork-upload", "--url", "https://example.com/d", "--file", "a.xlsx", "--ack-risk"],
            ["dowork-save-draft", "--url", "https://example.com/d", "--qid", "1"],
            ["dowork-save-draft", "--url", "https://example.com/d", "--qid", "1", "--ack-risk"],
        ]
        for args in cases:
            proc = subprocess.run(
                [sys.executable, cli, *args],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(proc.returncode, 2, msg=f"args={args} stderr={proc.stderr}")

    def test_lint_student_chat_text_and_strip_markdown(self) -> None:
        good = (
            "嗯，这块我按你刚才提醒的改一下。设备登记和巡检我放在 P4 下面，"
            "主要记设备编号、名称、所在实验室和当前状态，刚入库默认就是“正常”。"
            "那像维修中、报废这种状态变更，我单独拉一个子加工放 P4 下面行不行？"
        )
        self.assertEqual(lint_student_chat_text(good), [])

        bad_md = (
            "### 修正版草案如下：\n"
            "1. **P4 设备台账与状态维护**：\n"
            "- **P4.1 设备登记**：写入 `EquipStatus='正常'`。\n"
            "2. **P5 借用管理**：\n"
            "```sql\nSELECT 1 FROM dual;\n```"
        )
        warns = lint_student_chat_text(bad_md)
        joined = "\n".join(warns)
        self.assertIn("fenced code block", joined)
        self.assertIn("bold syntax (**)", joined)
        self.assertIn("inline code backticks", joined)
        self.assertIn("heading", joined)
        self.assertIn("bullet list", joined)
        self.assertIn("numbered outline list", joined)

        stripped = strip_markdown_for_chat(bad_md)
        self.assertNotIn("**", stripped)
        self.assertNotIn("`", stripped)
        self.assertNotIn("###", stripped)
        self.assertNotIn("- ", stripped)
        self.assertIn("EquipStatus='正常'", stripped)
        self.assertIn("P4.1 设备登记", stripped)

        # Wall-of-text length threshold (>450 chars)
        wall = "嗯，我补充一下想法。" * 50
        self.assertGreater(len(wall), 450)
        wall_warns = lint_student_chat_text(wall)
        self.assertTrue(any("exceeds student-chat threshold" in w for w in wall_warns))

    def test_cli_and_copilot_strict_style_and_strip_markdown(self) -> None:
        cli = str(SCRIPT_DIR / "cli.py")
        copilot = str(SCRIPT_DIR.parent / "browser" / "chaoxing_copilot.py")
        bad_text = "### 修正版\n- **P4.1**：写入 `EquipStatus='正常'`"

        # 1) cli.py dialogue-send --strict-style rejects with rc=2 and STYLE_WARN
        p_cli = subprocess.run(
            [
                sys.executable,
                "-B",
                cli,
                "dialogue-send",
                "--url",
                "https://example.com/s",
                "--record-uuid",
                "r1",
                "--text",
                bad_text,
                "--auto-send",
                "--ack-risk",
                "--strict-style",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertEqual(p_cli.returncode, 2, msg=p_cli.stderr)
        self.assertIn("STYLE_WARN:", p_cli.stderr)
        self.assertIn("--strict-style", p_cli.stderr)

        # 2) chaoxing_copilot.py dialogue-prefill & ai-prefill --strict-style reject with rc=2
        for subcmd in ("dialogue-prefill", "ai-prefill"):
            p_cop = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    copilot,
                    subcmd,
                    "--text",
                    bad_text,
                    "--confirm-draft",
                    "--strict-style",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(p_cop.returncode, 2, msg=f"{subcmd}: {p_cop.stderr}")
            self.assertIn("STYLE_WARN:", p_cop.stderr)

        # 3) chaoxing_copilot.py dialogue-send & ai-send --strict-style reject with rc=2
        for subcmd in ("dialogue-send", "ai-send"):
            p_send = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    copilot,
                    subcmd,
                    "--text",
                    bad_text,
                    "--auto-send",
                    "--ack-risk",
                    "--strict-style",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(p_send.returncode, 2, msg=f"{subcmd}: {p_send.stderr}")
            self.assertIn("STYLE_WARN:", p_send.stderr)

        # 4) --strip-markdown clears Markdown warnings; a two-beat conversational turn passes
        # --strict-style past the style gate (fails later trying to reach CDP port with rc=1, NOT rc=2)
        md_conversational = (
            "嗯，这块我按你刚才说的改一下。**设备登记**放在 P4 下面，写入 `EquipStatus='正常'`。"
            "比如刚入库的设备要送去维修的话，我单独加一条状态变更记录行不行？"
        )
        p_stripped = subprocess.run(
            [
                sys.executable,
                "-B",
                copilot,
                "--port",
                "19999",
                "dialogue-prefill",
                "--text",
                md_conversational,
                "--confirm-draft",
                "--strip-markdown",
                "--strict-style",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertNotIn("STYLE_WARN:", p_stripped.stderr)
        self.assertNotEqual(p_stripped.returncode, 2, msg=p_stripped.stderr)

        # Stripping Markdown alone does NOT bypass the two-beat rule on a bare report fragment
        p_bare = subprocess.run(
            [
                sys.executable,
                "-B",
                copilot,
                "--port",
                "19999",
                "dialogue-prefill",
                "--text",
                bad_text,
                "--confirm-draft",
                "--strip-markdown",
                "--strict-style",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertEqual(p_bare.returncode, 2, msg=p_bare.stderr)
        self.assertIn("NO_FOLLOWUP_QUESTION", p_bare.stderr)
        self.assertIn("NO_CONCRETE_EXAMPLE", p_bare.stderr)


if __name__ == "__main__":
    unittest.main()
