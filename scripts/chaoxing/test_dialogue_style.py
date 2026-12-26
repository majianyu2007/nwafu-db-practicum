#!/usr/bin/env python3
"""Unit tests for the two-beat natural student-dialogue style gate."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.parent
BROWSER_DIR = REPO_ROOT / "scripts" / "browser"
for _p in (SCRIPT_DIR, BROWSER_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from client import (  # noqa: E402
    check_student_chat_style as client_check_style,
    lint_student_chat_text as client_lint_style,
    strip_markdown_for_chat as client_strip_md,
)
from dialogue_style import (  # noqa: E402
    STUDENT_CHAT_MAX_CHARS,
    STUDENT_CHAT_MAX_PARAGRAPHS,
    STUDENT_CHAT_MIN_CHARS,
    check_student_chat_style,
    lint_student_chat_text,
    normalize_cli_text,
    strip_markdown_for_chat,
)


class DialogueStyleRuleTests(unittest.TestCase):
    def test_client_reexports_match_module(self) -> None:
        self.assertIs(client_check_style, check_student_chat_style)
        self.assertIs(client_lint_style, lint_student_chat_text)
        self.assertIs(client_strip_md, strip_markdown_for_chat)

    def test_good_opening_middle_closing_turns_pass(self) -> None:
        opening = (
            "你好，我这次数据库实训选的是健身房会员与私教预约系统，目前在理需求。"
            "比如新会员刚办完月卡，前台登记完他就可以直接约私教课了。"
            "我就想先跟你确认一下，我先从办卡到预约这段开始梳业务流程，会不会太宽？"
        )
        res_open = check_student_chat_style(opening, phase="opening")
        self.assertTrue(res_open["ok"], msg=res_open)
        self.assertEqual(res_open["codes"], [])
        self.assertEqual(res_open["question_count"], 1)
        self.assertTrue(res_open["has_example"])

        middle_variants = [
            (
                "嗯，这块我按你刚才提醒的改一下。设备登记和巡检我放在 P4 下面，"
                "主要记设备编号、名称、所在实验室和当前状态，刚入库默认就是“正常”。"
                "那像维修中、报废这种状态变更，我单独拉一个子加工放 P4 下面行不行？"
            ),
            (
                "明白，那我把预约单和消课记录拆成两张表来记，这样取消时也不用改历史流水。\n\n"
                "比如有个会员周一约了周三的私教课，结果周二临时取消了，这种情况下直接把预约状态改成已取消就行吗？"
            ),
            (
                "有道理，刚才我没考虑到教练排班冲突。如果同一个教练在下午三点同时被两个会员约到了的话，"
                "我是直接在预约表上加唯一约束好，还是放触发器里拦一下更合适？"
            ),
            (
                "收到，那我把借还书分开画。要是读者一次借了三本，只还了其中两本，"
                "借阅单主表上的状态应该怎么标比较顺手？"
            ),
            (
                "好的，那我把退费单独拆出去。举个例子，会员卡还剩一半次数但要退卡，"
                "这种情况是直接把卡置为冻结，还是另建一条退费申请单比较好？"
            ),
        ]
        for msg in middle_variants:
            res = check_student_chat_style(msg, phase="middle")
            self.assertTrue(res["ok"], msg=f"{msg}\n-> {res}")
            self.assertTrue(res["has_example"], msg=msg)
            self.assertGreaterEqual(res["question_count"], 1, msg=msg)
            self.assertLessEqual(res["question_count"], 2, msg=msg)
            self.assertLessEqual(res["paragraph_count"], STUDENT_CHAT_MAX_PARAGRAPHS, msg=msg)
            self.assertGreaterEqual(res["char_count"], STUDENT_CHAT_MIN_CHARS, msg=msg)
            self.assertLessEqual(res["char_count"], STUDENT_CHAT_MAX_CHARS, msg=msg)

        closing = (
            "行，那这一块我就先按刚才聊的定下来：会员卡、预约单和消课记录分开建表，"
            "取消预约时按状态回滚剩余次数。谢谢你帮我顺了一遍，我去画图整理数据字典。"
        )
        res_close = check_student_chat_style(closing, phase="closing")
        self.assertTrue(res_close["ok"], msg=res_close)
        self.assertEqual(res_close["question_count"], 0)
        self.assertFalse(res_close["has_example"])

    def test_bad_ai_report_wall_triggers_multiple_codes(self) -> None:
        bad = (
            "### 方案如下：\n"
            "1. **会员办卡与课程预约模块**：记录 `member_id, card_type, coach_id, book_status`，实现业务闭环。\n"
            "2. **设备台账与维护模块**：\n"
            "• **P4.1 设备登记**：写入 equipId、equipName、labRoomId。\n"
            "（1）第一、统一校验规则；（2）第二、如下所示解决核心痛点。\n"
            "```sql\nSELECT 1 FROM dual;\n```\n"
            "综上，从数据一致性维度以下为最终结果。"
        )
        res = check_student_chat_style(bad, phase="middle")
        self.assertFalse(res["ok"])
        codes = set(res["codes"])
        for expected in (
            "MARKDOWN_CODE_BLOCK",
            "MARKDOWN_BOLD",
            "MARKDOWN_INLINE_CODE",
            "MARKDOWN_HEADING",
            "MARKDOWN_BULLET",
            "NUMBERED_LIST",
            "FIELD_LIST_DUMP",
            "AI_REPORT_TONE",
            "TOO_MANY_PARAGRAPHS",
            "NO_FOLLOWUP_QUESTION",
        ):
            self.assertIn(expected, codes, msg=f"Missing {expected} in {codes}")
        self.assertIn("NO_CONCRETE_EXAMPLE", res["hint_codes"])

    def test_chinese_ordinals_and_bullet_symbols_and_length_bounds(self) -> None:
        # Chinese ordinal list (第一、第二、)
        ordinals = "嗯，我改一下。第一、先把会员卡独立出来；第二、再把预约和消课分开。比如办卡后约课这种场景行不行？"
        res_ord = check_student_chat_style(ordinals, phase="middle")
        self.assertIn("NUMBERED_LIST", res_ord["codes"])

        # Bullet with •
        bullet = "• 先建会员卡表\n• 再建预约表\n比如会员约课取消了怎么处理？"
        res_bul = check_student_chat_style(bullet, phase="middle")
        self.assertIn("MARKDOWN_BULLET", res_bul["codes"])
        self.assertNotIn("•", strip_markdown_for_chat(bullet))

        # Too short
        res_short = check_student_chat_style("嗯，知道了。", phase="middle")
        self.assertIn("TOO_SHORT", res_short["codes"])
        self.assertIn("NO_FOLLOWUP_QUESTION", res_short["codes"])
        self.assertIn("NO_CONCRETE_EXAMPLE", res_short["hint_codes"])

        # Too long (> 320 chars)
        long_msg = (
            "嗯，我按你说的整理一下，"
            + "会员办卡后预约私教课并记录消课次数，" * 20
            + "比如会员临时取消预约的话，状态怎么改？"
        )
        self.assertGreater(len(long_msg), STUDENT_CHAT_MAX_CHARS)
        res_long = check_student_chat_style(long_msg, phase="middle")
        self.assertIn("TOO_LONG", res_long["codes"])

        # 3+ questions (interrogator style)
        multi_q = (
            "嗯，我想再确认一下。比如会员取消预约后，次数怎么退？"
            "教练那边怎么通知？过期卡还能不能约？违约记录放哪张表？"
        )
        res_mq = check_student_chat_style(multi_q, phase="middle")
        self.assertIn("TOO_MANY_QUESTIONS", res_mq["codes"])

        # Closing turn also blocks 3+ questions
        res_cq = check_student_chat_style(multi_q, phase="closing")
        self.assertIn("TOO_MANY_QUESTIONS", res_cq["codes"])

    def test_weak_continuity_is_non_blocking_hint(self) -> None:
        msg = (
            "预约取消：会员周一约了周三的课，比如周二晚上临时请假取消了，"
            "我直接把预约记录里的状态改成已取消行不行？"
        )
        res = check_student_chat_style(msg, phase="middle")
        self.assertTrue(res["ok"], msg=f"Hints must not block: {res}")
        self.assertIn("WEAK_CONTINUITY", res["hint_codes"])
        self.assertTrue(any("section header" in h for h in res["hints"]))

    def test_invalid_phase_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            check_student_chat_style("测试消息", phase="invalid")

    def test_question_mark_in_url_not_counted(self) -> None:
        msg = (
            "嗯，我看了刚才你提的页面 https://example.com/a?x=1&y=2 ，"
            "比如会员办卡后预约私教课却取消了，我还是想把状态单独抽出来。"
        )
        res = check_student_chat_style(msg, phase="middle")
        self.assertEqual(res["question_count"], 0)
        self.assertIn("NO_FOLLOWUP_QUESTION", res["codes"])

    def test_normalize_cli_text_recovers_surrogateescape_utf8(self) -> None:
        sample = "嗯，比如会员办卡后临时取消预约，这种场景怎么改？"
        surrogate_escaped = sample.encode("utf-8").decode("ascii", "surrogateescape")
        from unittest.mock import patch

        with patch("sys.getfilesystemencoding", return_value="ascii"):
            self.assertEqual(normalize_cli_text(surrogate_escaped), sample)
        self.assertEqual(normalize_cli_text(sample), sample)

    def test_t54_strip_preserves_negative_math_and_subtraction(self) -> None:
        text = "- 100 + 30 = -70\n结果是 2 ** 3 + x**2 = 12"
        stripped = strip_markdown_for_chat(text)
        self.assertEqual(stripped, text)
        # Ensure normal Chinese bullet still gets stripped alongside preserved math line
        mixed = "- 先建会员卡表\n- 100 + 30 = -70"
        mixed_stripped = strip_markdown_for_chat(mixed)
        self.assertIn("先建会员卡表", mixed_stripped)
        self.assertNotIn("- 先建会员卡表", mixed_stripped)
        self.assertIn("- 100 + 30 = -70", mixed_stripped)
        # Bold still stripped while exponentiation preserved
        bold_and_pow = "这里是**重点内容**，计算 2 ** 3 和 x**2 都得保留"
        bp_stripped = strip_markdown_for_chat(bold_and_pow)
        self.assertIn("重点内容", bp_stripped)
        self.assertNotIn("**重点内容**", bp_stripped)
        self.assertIn("2 ** 3", bp_stripped)
        self.assertIn("x**2", bp_stripped)
        # Linter must NOT emit false MARKDOWN_BOLD or MARKDOWN_BULLET on math
        res = check_student_chat_style(
            "嗯，比如退卡扣款按 - 100 + 30 = -70 算，权重按 2 ** 3 来估，这样写对吗？",
            phase="middle",
        )
        self.assertNotIn("MARKDOWN_BOLD", res["codes"])
        self.assertNotIn("MARKDOWN_BULLET", res["codes"])
        self.assertTrue(res["ok"], msg=res)

    def test_t55_strip_preserves_sql_subtraction_and_col_expr(self) -> None:
        sql_text = "SELECT amount\n- discount AS total FROM orders;"
        self.assertEqual(strip_markdown_for_chat(sql_text), sql_text)
        col_expr = "amount\n- col"
        self.assertEqual(strip_markdown_for_chat(col_expr), col_expr)
        # Linter should not report SQL subtraction line as a Markdown bullet
        res = check_student_chat_style(
            "SELECT amount\n- discount AS total FROM orders;",
            phase="confirm",
        )
        self.assertNotIn("MARKDOWN_BULLET", res["codes"])

    def test_t56_strip_preserves_fenced_code_and_inline_code_semantics(self) -> None:
        fenced = (
            "先看这段：\n"
            "```sql\n"
            "SELECT amount\n"
            "- discount AS total,\n"
            "  2 ** 3 AS power_val\n"
            "FROM orders;\n"
            "```\n"
            "以及行内 `x**2 - 100` 和 **加粗说明**"
        )
        stripped = strip_markdown_for_chat(fenced)
        self.assertNotIn("```", stripped)
        self.assertNotIn("`", stripped)
        self.assertIn("- discount AS total,", stripped)
        self.assertIn("2 ** 3 AS power_val", stripped)
        self.assertIn("x**2 - 100", stripped)
        self.assertIn("加粗说明", stripped)
        self.assertNotIn("**加粗说明**", stripped)

    def test_confirm_phase_and_repetitive_opening_hint(self) -> None:
        short_confirm = "行，这块就按刚才定的来。"
        res_confirm = check_student_chat_style(short_confirm, phase="confirm")
        self.assertTrue(res_confirm["ok"], msg=res_confirm)
        self.assertEqual(res_confirm["codes"], [])
        self.assertNotIn("WEAK_CONTINUITY", res_confirm["hint_codes"])

        # Same short confirm in middle phase still warns (too short / missing Q & example)
        res_mid = check_student_chat_style(short_confirm, phase="middle")
        self.assertFalse(res_mid["ok"])
        self.assertIn("TOO_SHORT", res_mid["codes"])

        # Consecutive repetitive opening emits non-blocking REPETITIVE_OPENING hint
        repeated = (
            "我明白了，预约单和消课记录分开建表。"
            "比如会员周一约了周三的课，周二取消了，那这种情况直接改状态行不行？"
        )
        recent_same = [
            "我明白了，会员卡先独立建表。比如办卡后冻结怎么记？",
            "我明白了，教练排班加唯一约束。比如撞车时怎么提示？",
        ]
        res_rep = check_student_chat_style(repeated, phase="middle", recent_turns=recent_same)
        self.assertTrue(res_rep["ok"], msg=f"Hint must not block: {res_rep}")
        self.assertIn("REPETITIVE_OPENING", res_rep["hint_codes"])
        self.assertTrue(any("2 consecutive turn" in h for h in res_rep["hints"]))

        # Different recent opener does NOT emit REPETITIVE_OPENING
        varied_recent = [
            "我明白了，会员卡先独立建表。比如办卡后冻结怎么记？",
            "有道理，刚才我没考虑排班冲突。要是两位会员同时约一个教练呢？",
        ]
        res_ok = check_student_chat_style(repeated, phase="middle", recent_turns=varied_recent)
        self.assertNotIn("REPETITIVE_OPENING", res_ok["hint_codes"])

    def test_natural_student_utterances_without_fixed_cues_pass(self) -> None:
        # Regression test for #287: natural undergraduate phrasing must not be blocked
        # just because it omits fixed trigger words like 比如 / 举个例子.
        utterances = [
            (
                "middle",
                "明白，那我把挂号单和缴费记录拆成两张表，挂号号做外键关联。你觉得退号退款的时候直接改挂号状态还是另开一条负数记录更合适？",
            ),
            (
                "middle",
                "哦，这样说我清楚多了。像图书借阅超期一天扣一块钱，算起来挺直观的。那如果以后收费标准调了，历史罚金要不要存一份快照字段？",
            ),
            (
                "opening",
                "你好，我做的是琴房预约管理系统，目前刚开始梳需求，想先弄清学生按小时预约和取消释放的边界。你觉得我先从学生预约这段理起行不行？",
            ),
            (
                "middle",
                "懂了，我先把课表和考勤分开记，一学期十节课左右也好核对。这种情况下缺勤记录是挂在考勤明细表里还是单独建一张违纪表比较好？",
            ),
        ]
        for phase, text in utterances:
            res = check_student_chat_style(text, phase=phase)
            self.assertTrue(res["ok"], msg=f"phase={phase} text={text}\n-> {res}")
            self.assertEqual(res["codes"], [], msg=res)
            self.assertTrue(res["has_example"], msg=f"Expected concrete business cue in: {text}")

        # Even a valid question with zero concrete-example cues stays ok=True (hint only).
        plain_q = "好的，那这一部分我就先按照刚才讨论的思路往下理，等画完草图再核对一遍，下一步是不是该先确认实体关系？"
        res_plain = check_student_chat_style(plain_q, phase="middle")
        self.assertTrue(res_plain["ok"], msg=res_plain)
        self.assertEqual(res_plain["codes"], [])
        self.assertIn("NO_CONCRETE_EXAMPLE", res_plain["hint_codes"])


class DialogueStyleCliTests(unittest.TestCase):
    def test_dialogue_check_style_under_non_utf8_locale(self) -> None:
        cli = str(SCRIPT_DIR / "cli.py")
        good_middle = (
            "嗯，这块我按你刚才说的改一下。预约和消课我拆成两张表来记，"
            "比如会员周一约了周三的课，周二临时取消了，这种场景直接改预约状态就行吗？"
        )
        bad_middle = "方案如下：先把会员卡表建好，实现业务闭环，如下所示。"
        closing_ok = (
            "行，那我就先按刚才聊的定下来：会员卡、预约单和消课记录分开建表，"
            "取消预约时按状态回滚剩余次数，谢谢你刚才帮我顺了一遍。"
        )

        env = os.environ.copy()
        env["LC_ALL"] = "C"
        env["PYTHONUTF8"] = "0"
        env["PYTHONIOENCODING"] = ""

        # 1) Good middle draft passes with --strict-style --json under LC_ALL=C / PYTHONUTF8=0
        p_ok = subprocess.run(
            [
                sys.executable,
                "-B",
                cli,
                "dialogue-check-style",
                "--text",
                good_middle,
                "--phase",
                "middle",
                "--strict-style",
                "--json",
            ],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertEqual(p_ok.returncode, 0, msg=p_ok.stderr + p_ok.stdout)
        data_ok = json.loads(p_ok.stdout)
        self.assertTrue(data_ok["ok"])
        self.assertEqual(data_ok["phase"], "middle")
        self.assertTrue(data_ok["has_example"])
        self.assertEqual(data_ok["question_count"], 1)

        # 2) Bad middle draft exits 2 under --strict-style, exits 0 without --strict-style
        p_bad_strict = subprocess.run(
            [
                sys.executable,
                "-B",
                cli,
                "dialogue-check-style",
                "--text",
                bad_middle,
                "--phase",
                "middle",
                "--strict-style",
                "--json",
            ],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertEqual(p_bad_strict.returncode, 2, msg=p_bad_strict.stderr)
        data_bad = json.loads(p_bad_strict.stdout)
        self.assertFalse(data_bad["ok"])
        self.assertIn("AI_REPORT_TONE", data_bad["codes"])
        self.assertIn("NO_FOLLOWUP_QUESTION", data_bad["codes"])
        self.assertIn("NO_CONCRETE_EXAMPLE", data_bad["hint_codes"])

        p_bad_soft = subprocess.run(
            [
                sys.executable,
                "-B",
                cli,
                "dialogue-check-style",
                "--text",
                bad_middle,
                "--phase",
                "middle",
            ],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertEqual(p_bad_soft.returncode, 0, msg=p_bad_soft.stderr)
        self.assertIn("[WARN]", p_bad_soft.stdout)
        self.assertIn("STYLE_WARN:", p_bad_soft.stdout)

        # 3) Closing text with 0 questions passes --phase closing but fails --phase middle
        p_close = subprocess.run(
            [
                sys.executable,
                "-B",
                cli,
                "dialogue-check-style",
                "--text",
                closing_ok,
                "--phase",
                "closing",
                "--strict-style",
                "--json",
            ],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertEqual(p_close.returncode, 0, msg=p_close.stderr)
        self.assertTrue(json.loads(p_close.stdout)["ok"])

        p_close_as_mid = subprocess.run(
            [
                sys.executable,
                "-B",
                cli,
                "dialogue-check-style",
                "--text",
                closing_ok,
                "--phase",
                "middle",
                "--strict-style",
                "--json",
            ],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertEqual(p_close_as_mid.returncode, 2)
        self.assertIn("NO_FOLLOWUP_QUESTION", json.loads(p_close_as_mid.stdout)["codes"])

    def test_copilot_phase_flag_wired_on_prefill_and_send(self) -> None:
        copilot = str(BROWSER_DIR / "chaoxing_copilot.py")
        closing_ok = (
            "行，那我就先按刚才聊的定下来：会员卡、预约单和消课记录分开建表，"
            "取消预约时按状态回滚剩余次数，谢谢你刚才帮我顺了一遍。"
        )
        # In middle phase, closing_ok fails style gate (rc=2)
        p_mid = subprocess.run(
            [
                sys.executable,
                "-B",
                copilot,
                "--port",
                "19999",
                "dialogue-prefill",
                "--text",
                closing_ok,
                "--phase",
                "middle",
                "--confirm-draft",
                "--strict-style",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertEqual(p_mid.returncode, 2)
        self.assertIn("NO_FOLLOWUP_QUESTION", p_mid.stderr)

        # In closing phase, closing_ok clears style gate (fails later trying to connect to port 19999 -> rc=1)
        p_close = subprocess.run(
            [
                sys.executable,
                "-B",
                copilot,
                "--port",
                "19999",
                "dialogue-prefill",
                "--text",
                closing_ok,
                "--phase",
                "closing",
                "--confirm-draft",
                "--strict-style",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertNotIn("STYLE_WARN:", p_close.stderr)
        self.assertNotEqual(p_close.returncode, 2, msg=p_close.stderr)

        # ai-send and dialogue-send accept --phase flag and refuse on missing example/question
        for subcmd in ("ai-send", "dialogue-send"):
            p_send = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    copilot,
                    subcmd,
                    "--text",
                    closing_ok,
                    "--phase",
                    "middle",
                    "--auto-send",
                    "--ack-risk",
                    "--strict-style",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(p_send.returncode, 2, msg=f"{subcmd}: {p_send.stderr}")
            self.assertIn("NO_FOLLOWUP_QUESTION", p_send.stderr)


if __name__ == "__main__":
    unittest.main()
