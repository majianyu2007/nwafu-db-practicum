#!/usr/bin/env python3
"""Unit tests for Chaoxing AI entry points, `tasks` tab routing, and fuse guards."""

from __future__ import annotations

import argparse
import io
import json
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parent.parent
BROWSER_DIR = REPO_ROOT / "scripts" / "browser"
CHAOXING_DIR = REPO_ROOT / "scripts" / "chaoxing"
for _p in (str(BROWSER_DIR), str(CHAOXING_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import chaoxing_copilot as copilot  # noqa: E402
import cli as chaoxing_cli  # noqa: E402
from client import ChaoxingError, Course  # noqa: E402


class TestChaoxingCopilotTasksEntry(unittest.TestCase):
    def test_allowed_modules_includes_tasks_and_ai_practice(self) -> None:
        self.assertIn("tasks", copilot.ALLOWED_MODULES)
        self.assertIn("ai-practice", copilot.ALLOWED_MODULES)

    def test_resolve_tasks_module_url_prefers_task_engine_redirect(self) -> None:
        fake_client = MagicMock()
        fake_client._request_json_get_or_post.return_value = {
            "data": [{"id": "task-123", "name": "数据库综合实践"}]
        }
        fake_client.request_text.return_value = (
            "http://task.chaoxing.com/studyPlan/list?encryTaskUserId=abc",
            "<html></html>",
        )
        url = copilot._resolve_tasks_module_url(
            fake_client,
            {"url": "https://mooc2-ans.chaoxing.com/mycourse/stu", "nav_urls": {}},
            "1001",
            "2002",
            "https://mobilelearn.chaoxing.com/page/active/stuActiveList?courseid=1001",
        )
        self.assertEqual(
            url, "https://task.chaoxing.com/studyPlan/list?encryTaskUserId=abc"
        )
        fake_client._request_json_get_or_post.assert_called_once()
        self.assertIn("taskId=task-123", fake_client.request_text.call_args.args[0])
        self.assertIn("moocClassId=2002", fake_client.request_text.call_args.args[0])

    def test_resolve_tasks_module_url_skips_failed_entry_and_uses_next(self) -> None:
        fake_client = MagicMock()
        fake_client._request_json_get_or_post.return_value = {
            "data": [{"id": "bad-1"}, {"id": "good-2"}]
        }
        fake_client.request_text.side_effect = [
            ("https://mooc1.chaoxing.com/error", ""),
            ("https://task.chaoxing.com/studyPlan/list?encryTaskUserId=ok2", ""),
        ]
        url = copilot._resolve_tasks_module_url(
            fake_client,
            {"url": "https://mooc2-ans.chaoxing.com/mycourse/stu", "nav_urls": {}},
            "1001",
            "2002",
            "https://mobilelearn.chaoxing.com/page/active/stuActiveList",
        )
        self.assertEqual(
            url, "https://task.chaoxing.com/studyPlan/list?encryTaskUserId=ok2"
        )

    def test_resolve_tasks_module_url_falls_back_to_nav_then_stu_active(self) -> None:
        fake_client = MagicMock()
        fake_client._request_json_get_or_post.side_effect = RuntimeError("timeout")

        url_nav = copilot._resolve_tasks_module_url(
            fake_client,
            {
                "url": "https://mooc2-ans.chaoxing.com/mycourse/stu",
                "nav_urls": {"任务": "/page/task/entry?courseid=1001"},
            },
            "1001",
            "2002",
            "https://mobilelearn.chaoxing.com/page/active/stuActiveList",
        )
        self.assertEqual(
            url_nav, "https://mooc2-ans.chaoxing.com/page/task/entry?courseid=1001"
        )

        url_fallback = copilot._resolve_tasks_module_url(
            fake_client,
            {"url": "https://mooc2-ans.chaoxing.com/mycourse/stu", "nav_urls": {}},
            "1001",
            "2002",
            "https://mobilelearn.chaoxing.com/page/active/stuActiveList?x=1",
        )
        self.assertEqual(
            url_fallback, "https://mobilelearn.chaoxing.com/page/active/stuActiveList?x=1"
        )

    def test_module_match_key(self) -> None:
        self.assertEqual(
            copilot._module_match_key(
                "tasks", "https://task.chaoxing.com/studyPlan/list?encryTaskUserId=1"
            ),
            "task.chaoxing.com",
        )
        self.assertEqual(
            copilot._module_match_key(
                "tasks", "https://mobilelearn.chaoxing.com/page/active/stuActiveList"
            ),
            "stuActiveList",
        )
        self.assertEqual(
            copilot._module_match_key(
                "ai-practice",
                "https://mooc2-ans.chaoxing.com/mooc2-ans/qbank-ai/aiPracticeAssistant",
            ),
            "aiPracticeAssistant",
        )

    def test_cmd_open_module_notes_distinguish_tasks_vs_ai_practice(self) -> None:
        course_meta = {"course_id": "1001", "class_id": "2002", "name": "数据库综合实践"}
        for tab, expected_url, expected_kw in (
            (
                "tasks",
                "https://task.chaoxing.com/studyPlan/list?encryTaskUserId=x",
                "situationalDialogue",
            ),
            (
                "ai-practice",
                "https://mooc2-ans.chaoxing.com/mooc2-ans/qbank-ai/aiPracticeAssistant",
                "非计分",
            ),
        ):
            buf = io.StringIO()
            args = argparse.Namespace(port=9222, course="2002", tab=tab, new_tab=False)
            with (
                patch.object(copilot.cdp_client, "resolve_port", return_value=9222),
                patch.object(
                    copilot, "_resolve_module_url", return_value=(course_meta, expected_url)
                ),
                patch.object(
                    copilot,
                    "_open_or_navigate",
                    return_value={"id": "tab-1", "url": expected_url, "reused_tab": False},
                ) as mock_nav,
                patch.object(copilot.time, "sleep"),
                redirect_stdout(buf),
            ):
                rc = copilot.cmd_open_module(args)
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["module"], tab)
            self.assertIn(expected_kw, payload["note"])
            expected_match = (
                "task.chaoxing.com" if tab == "tasks" else "aiPracticeAssistant"
            )
            self.assertEqual(mock_nav.call_args.kwargs["match"], expected_match)

    def test_cmd_ai_open_practice_warns_non_scored(self) -> None:
        buf = io.StringIO()
        args = argparse.Namespace(
            port=9222, course="2002", surface="practice", new_tab=False
        )
        with (
            patch.object(copilot.cdp_client, "resolve_port", return_value=9222),
            patch.object(
                copilot,
                "_resolve_module_url",
                return_value=(
                    {"course_id": "1001", "class_id": "2002"},
                    "https://mooc2-ans.chaoxing.com/mooc2-ans/qbank-ai/aiPracticeAssistant",
                ),
            ),
            patch.object(
                copilot,
                "_open_or_navigate",
                return_value={"id": "tab-2", "url": "https://x", "reused_tab": False},
            ),
            patch.object(
                copilot.cdp_client,
                "select_tab",
                return_value={"id": "tab-2", "webSocketDebuggerUrl": "ws://127.0.0.1/x"},
            ),
            patch.object(copilot, "_eval_json", return_value={"surface": "ai_practice_init"}),
            patch.object(copilot.time, "sleep"),
            redirect_stdout(buf),
        ):
            rc = copilot.cmd_ai_open(args)
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertIn("非计分", payload["note"])
        self.assertIn("open-module --tab tasks", payload["note"])

    def test_cli_help_documents_tasks_vs_ai_practice(self) -> None:
        p1 = subprocess.run(
            [sys.executable, "-B", str(BROWSER_DIR / "chaoxing_copilot.py"), "open-module", "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        self.assertIn("tasks", p1.stdout)
        self.assertIn("situationalDialogue", p1.stdout)
        self.assertIn("aiPracticeAssistant", p1.stdout)

        p2 = subprocess.run(
            [sys.executable, "-B", str(BROWSER_DIR / "chaoxing_copilot.py"), "ai-open", "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        self.assertIn("open-module --tab tasks", p2.stdout)


class TestChaoxingCliTasksAndFuseGuards(unittest.TestCase):
    def _dummy_course(self) -> Course:
        return Course(
            course_id="1001",
            class_id="2002",
            name="数据库综合实践",
            url="https://mooc1.chaoxing.com/visit/stucoursemiddle",
            class_name="软工2503",
            teacher="教师",
        )

    def _base_summary(self, ai_uuid: str = "", hyper_link: str = "") -> dict:
        return {
            "course_id": "1001",
            "class_id": "2002",
            "task_count": 1,
            "tasks": [
                {
                    "task_id": "t1",
                    "name": "数据库实训任务",
                    "plan_finish_count": 0,
                    "plan_count": 2,
                    "speed_percent": 0,
                    "qualify_status": "未达标",
                    "groups": [
                        {
                            "sort": 1,
                            "name": "需求分析",
                            "allow_study": True,
                            "unlock_condition": "",
                            "plan_count": 2,
                            "plans": [
                                {
                                    "plan_id": "p1",
                                    "name": "AI实践-需求访谈",
                                    "plan_type": 15,
                                    "plan_type_name": "AI实践",
                                    "is_finish": bool(ai_uuid),
                                    "job_complete_rate": 100 if ai_uuid else 0,
                                    "total_score": 99.0 if ai_uuid else None,
                                    "hyper_link": hyper_link,
                                    "ai_publish_uuid": ai_uuid,
                                },
                                {
                                    "plan_id": "p2",
                                    "name": "阶段作业1",
                                    "plan_type": 2,
                                    "plan_type_name": "作业",
                                    "is_finish": False,
                                    "job_complete_rate": 0,
                                    "total_score": None,
                                    "hyper_link": "",
                                    "ai_publish_uuid": "",
                                },
                            ],
                        }
                    ],
                }
            ],
        }

    def test_cmd_tasks_shows_ai_publish_uuid_only_when_non_empty(self) -> None:
        course = self._dummy_course()
        for ai_uuid, should_show in (("ddd450b9-9438-41e4-98be-dd36e3db8665", True), ("", False)):
            fake_client = MagicMock()
            fake_client.resolve_course.return_value = course
            fake_client.get_course_context.return_value = {"url": course.url}
            fake_client.get_task_engine_summary.return_value = self._base_summary(ai_uuid=ai_uuid)

            buf = io.StringIO()
            args = SimpleNamespace(course="软工2503", json=False, out=None)
            with patch.object(chaoxing_cli, "_client_with_cookies", return_value=fake_client), redirect_stdout(buf):
                rc = chaoxing_cli.cmd_tasks(args)
            self.assertEqual(rc, 0)
            out = buf.getvalue()
            if should_show:
                self.assertIn(f"ai_publish_uuid={ai_uuid}", out)
            else:
                self.assertNotIn("ai_publish_uuid=", out)

    def test_cmd_ai_practice_info_missing_url_and_course_fuse_warning(self) -> None:
        fake_client = MagicMock()
        args = SimpleNamespace(url=None, course=None, json=False, out=None)
        with patch.object(chaoxing_cli, "_client_with_cookies", return_value=fake_client):
            with self.assertRaises(ChaoxingError) as ctx:
                chaoxing_cli.cmd_ai_practice_info(args)
        msg = str(ctx.exception)
        self.assertIn("open-module", msg)
        self.assertIn("--tab tasks", msg)
        self.assertIn("严禁猜 UUID", msg)
        self.assertIn("严禁 CDP 注入 Cookie", msg)
        self.assertIn("严禁抓前端 JS 逆向", msg)

    def test_cmd_ai_practice_info_unstarted_task_actionable_error(self) -> None:
        course = self._dummy_course()
        fake_client = MagicMock()
        fake_client.resolve_course.return_value = course
        fake_client.get_course_context.return_value = {"url": course.url}
        fake_client.get_task_engine_summary.return_value = self._base_summary(
            ai_uuid="", hyper_link=""
        )
        args = SimpleNamespace(url=None, course="软工2503", json=False, out=None)
        with patch.object(chaoxing_cli, "_client_with_cookies", return_value=fake_client):
            with self.assertRaises(ChaoxingError) as ctx:
                chaoxing_cli.cmd_ai_practice_info(args)
        msg = str(ctx.exception)
        self.assertIn("hyper_link 与 ai_publish_uuid 均为空", msg)
        self.assertIn("open-module --course \"软工2503\" --tab tasks", msg)
        self.assertIn("--tab ai-practice", msg)
        self.assertIn("situationalDialogue", msg)
        self.assertIn("--url", msg)
        self.assertIn("严禁猜 UUID", msg)
        self.assertIn("严禁 CDP 注入 Cookie", msg)
        self.assertIn("严禁抓前端 JS 逆向", msg)
        self.assertIn("2 次", msg)

    def test_cmd_ai_practice_info_with_uuid_resolves_pure_http(self) -> None:
        course = self._dummy_course()
        uuid_val = "ddd450b9-9438-41e4-98be-dd36e3db8665"
        fake_client = MagicMock()
        fake_client.resolve_course.return_value = course
        fake_client.get_course_context.return_value = {"url": course.url, "course_id": "1001", "class_id": "2002"}
        fake_client.get_task_engine_summary.return_value = self._base_summary(
            ai_uuid=uuid_val, hyper_link=""
        )
        fake_client.get_ai_practice_info.return_value = {
            "url": f"https://mooc2-ans.chaoxing.com/ai-evaluate/v2/answer?courseid=1001&clazzid=2002&publishRelationUuid={uuid_val}",
            "clean_url": f"https://mooc2-ans.chaoxing.com/ai-evaluate/v2/answer?courseid=1001&clazzid=2002&publishRelationUuid={uuid_val}",
            "title": "AI实践-需求访谈",
            "start_time": "2026-01-01",
            "end_time": "2026-12-31",
            "reach_standard": 60,
            "score_strict_level": "normal",
            "not_allow_paste": 1,
            "answer_count": 1,
            "remain_answer_count": 99,
            "score_count": 1,
            "remain_score_count": 99,
            "answer_count_limit": 100,
            "user_character": "学生",
            "ai_character": "导师",
            "model_mode": "platform",
            "requirement": "完成需求访谈",
            "prologue": "你好",
            "answer_records": [],
        }
        buf = io.StringIO()
        args = SimpleNamespace(url=None, course="软工2503", plan=None, include_done=False, json=False, out=None)
        with patch.object(chaoxing_cli, "_client_with_cookies", return_value=fake_client), redirect_stdout(buf):
            rc = chaoxing_cli.cmd_ai_practice_info(args)
        self.assertEqual(rc, 0)
        called_url = fake_client.get_ai_practice_info.call_args.args[0]
        self.assertIn(f"publishRelationUuid={uuid_val}", called_url)
        self.assertIn("via=ai_publish_uuid", buf.getvalue())

    def test_cmd_ai_practice_info_unstarted_resolves_via_get_to_study_url(self) -> None:
        course = self._dummy_course()
        summary = self._base_summary(ai_uuid="", hyper_link="")
        summary["tasks"][0]["encry_task_user_id"] = "enc-tu-demo"
        summary["tasks"][0]["groups"][0]["plans"][0]["encrypt_plan_id"] = "enc-plan-demo"

        resolved_raw = (
            "https://mooc2-ans.chaoxing.com/ai-evaluate/v2/answer"
            "?courseid=1001&clazzid=2002&cpi=555666777&publishRelationUuid=pub-fresh-1&__from=taskEngine"
        )
        clean_expected = (
            "https://mooc2-ans.chaoxing.com/ai-evaluate/v2/answer"
            "?courseid=1001&clazzid=2002&publishRelationUuid=pub-fresh-1"
        )
        fake_client = MagicMock()
        fake_client.resolve_course.return_value = course
        fake_client.get_course_context.return_value = {"url": course.url, "course_id": "1001", "class_id": "2002"}
        fake_client.get_task_engine_summary.return_value = summary
        fake_client.get_plan_study_url.return_value = {"ok": True, "url": resolved_raw, "data": {"url": resolved_raw}}
        fake_client.get_ai_practice_info.return_value = {
            "url": resolved_raw,
            "clean_url": clean_expected,
            "title": "AI实践-需求访谈",
            "start_time": "2026-01-01",
            "end_time": "2026-12-31",
            "reach_standard": 60,
            "score_strict_level": "normal",
            "not_allow_paste": 1,
            "answer_count": 0,
            "remain_answer_count": 100,
            "score_count": 0,
            "remain_score_count": 100,
            "answer_count_limit": 100,
            "user_character": "学生",
            "ai_character": "导师",
            "model_mode": "platform",
            "requirement": "完成需求访谈",
            "prologue": "你好",
            "answer_records": [],
        }
        buf = io.StringIO()
        args = SimpleNamespace(url=None, course="软工2503", plan="需求访谈", include_done=False, json=False, out=None)
        with patch.object(chaoxing_cli, "_client_with_cookies", return_value=fake_client), redirect_stdout(buf):
            rc = chaoxing_cli.cmd_ai_practice_info(args)
        self.assertEqual(rc, 0)
        fake_client.get_plan_study_url.assert_called_once_with("enc-tu-demo", "enc-plan-demo")
        fake_client.get_ai_practice_info.assert_called_once_with(resolved_raw)
        out = buf.getvalue()
        self.assertIn("via=getToStudyUrl", out)
        self.assertIn(f"URL: {clean_expected}", out)
        self.assertNotIn("555666777", out)

    def test_dialogue_init_and_submit_pure_cli_with_course_flag(self) -> None:
        course = self._dummy_course()
        summary = self._base_summary(ai_uuid="", hyper_link="")
        summary["tasks"][0]["encry_task_user_id"] = "enc-tu-demo"
        summary["tasks"][0]["groups"][0]["plans"][0]["encrypt_plan_id"] = "enc-plan-demo"
        clean_url = (
            "https://mooc2-ans.chaoxing.com/ai-evaluate/v2/answer"
            "?courseid=1001&clazzid=2002&publishRelationUuid=pub-fresh-2"
        )
        fake_client = MagicMock()
        fake_client.resolve_course.return_value = course
        fake_client.get_course_context.return_value = {"url": course.url, "course_id": "1001", "class_id": "2002"}
        fake_client.get_task_engine_summary.return_value = summary
        fake_client.get_plan_study_url.return_value = {"ok": True, "url": clean_url, "data": {"url": clean_url}}
        fake_client.dialogue_init.return_value = {
            "ok": True,
            "reused_active": False,
            "url": clean_url,
            "clean_url": clean_url,
            "record_uuid": "rec-123",
            "remain_answer_count": 99,
            "prologue": "请介绍你的设计",
        }
        fake_client.dialogue_submit.return_value = {
            "ok": True,
            "record_uuid": "rec-123",
            "evaluation": {
                "score": 91,
                "result": {
                    "totalScore": 91,
                    "points": [{"name": "任务完成度", "score": 28}],
                    "summary": "整体闭环完整",
                },
            },
        }

        buf_init = io.StringIO()
        init_args = SimpleNamespace(
            url=None,
            course="软工2503",
            plan=None,
            include_done=False,
            reuse_active=True,
            ack_risk=True,
            json=False,
            out=None,
        )
        with patch.object(chaoxing_cli, "_client_with_cookies", return_value=fake_client), redirect_stdout(buf_init):
            rc = chaoxing_cli.cmd_dialogue_init(init_args)
        self.assertEqual(rc, 0)
        self.assertIn("recordUuid=rec-123", buf_init.getvalue())
        self.assertIn(f"URL: {clean_url}", buf_init.getvalue())

        buf_sub = io.StringIO()
        sub_args = SimpleNamespace(
            url=None,
            course="软工2503",
            plan=None,
            include_done=False,
            record_uuid="rec-123",
            confirm_submit=True,
            ack_risk=True,
            json=False,
            out=None,
        )
        with patch.object(chaoxing_cli, "_client_with_cookies", return_value=fake_client), redirect_stdout(buf_sub):
            rc = chaoxing_cli.cmd_dialogue_submit(sub_args)
        self.assertEqual(rc, 0)
        sub_out = buf_sub.getvalue()
        self.assertIn("score=91", sub_out)
        self.assertIn("任务完成度: 28分", sub_out)
        self.assertIn("整体闭环完整", sub_out)

    def test_cmd_ai_practice_info_uses_direct_hyperlink_when_present(self) -> None:
        course = self._dummy_course()
        direct = (
            "https://mooc2-ans.chaoxing.com/mooc2-ans-vue/situationalDialogue"
            "?courseid=1001&clazzid=2002&publishRelationUuid=pub-1"
        )
        fake_client = MagicMock()
        fake_client.resolve_course.return_value = course
        fake_client.get_course_context.return_value = {"url": course.url}
        fake_client.get_task_engine_summary.return_value = self._base_summary(
            ai_uuid="pub-1", hyper_link=direct
        )
        fake_client.get_ai_practice_info.return_value = {
            "title": "AI实践-需求访谈",
            "start_time": "2026-01-01",
            "end_time": "2026-12-31",
            "reach_standard": 60,
            "score_strict_level": "normal",
            "not_allow_paste": 1,
            "answer_count": 0,
            "remain_answer_count": 100,
            "score_count": 0,
            "remain_score_count": 100,
            "answer_count_limit": 100,
            "user_character": "学生",
            "ai_character": "导师",
            "model_mode": "platform",
            "requirement": "完成需求访谈",
            "prologue": "你好",
            "answer_records": [],
        }
        buf = io.StringIO()
        args = SimpleNamespace(url=None, course="软工2503", json=False, out=None)
        with patch.object(chaoxing_cli, "_client_with_cookies", return_value=fake_client), redirect_stdout(buf):
            rc = chaoxing_cli.cmd_ai_practice_info(args)
        self.assertEqual(rc, 0)
        fake_client.get_ai_practice_info.assert_called_once_with(direct)
        self.assertIn("AI实践-需求访谈", buf.getvalue())


class TestSkillAndDocsRedLines(unittest.TestCase):
    def test_skill_md_contains_three_global_red_lines(self) -> None:
        text = (REPO_ROOT / "SKILL.md").read_text(encoding="utf-8")
        for needle in (
            "AI 情景对话熔断红线",
            "situationalDialogue",
            "aiPracticeAssistant",
            "严禁猜 UUID",
            "严禁 CDP 强注 Cookie",
            "严禁下载前端 JS 逆向",
            "数据字典防偷懒与真实验收红线",
            "Oracle 19c UTF-8 字节长度",
            "亿图 / SVG 全页视觉验收红线",
            "zipfile",
        ):
            self.assertIn(needle, text)

    def test_chaoxing_docs_contain_distinction_and_fuse_rule(self) -> None:
        for rel in (
            "references/browser/managed-browser.md",
            "references/chaoxing-api/README.md",
            "scripts/chaoxing/README.md",
        ):
            text = (REPO_ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("situationalDialogue", text, msg=rel)
            self.assertIn("aiPracticeAssistant", text, msg=rel)
            self.assertIn("--tab tasks", text, msg=rel)
            self.assertIn("2 次", text, msg=rel)
            self.assertIn("JS 逆向", text, msg=rel)


if __name__ == "__main__":
    unittest.main()
