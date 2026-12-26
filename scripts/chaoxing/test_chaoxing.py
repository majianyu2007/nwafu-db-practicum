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
    build_insert_attach_html,
    format_human_size,
    multipart_encode,
    parse_dowork_html,
    parse_evaluate_stream_sse,
    parse_scene_chat_sse,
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

    def test_cli_safety_gates_return_2(self) -> None:
        cli = str(SCRIPT_DIR / "cli.py")
        cases = [
            ["dialogue-init", "--url", "https://example.com/s"],
            ["dialogue-send", "--url", "https://example.com/s", "--record-uuid", "r1", "--text", "hi"],
            ["dialogue-submit", "--url", "https://example.com/s", "--record-uuid", "r1"],
            ["dialogue-submit", "--url", "https://example.com/s", "--record-uuid", "r1", "--confirm-submit"],
            ["dowork-upload", "--url", "https://example.com/d", "--file", "a.xlsx"],
            ["dowork-save-draft", "--url", "https://example.com/d", "--qid", "1"],
        ]
        for args in cases:
            proc = subprocess.run(
                [sys.executable, cli, *args],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 2, msg=f"args={args} stderr={proc.stderr}")


if __name__ == "__main__":
    unittest.main()
