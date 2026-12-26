#!/usr/bin/env python3
"""Security, redaction (T16), unified auth-gate, cookie-import, and install-safety tests."""

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.parent
BROWSER_DIR = REPO_ROOT / "scripts" / "browser"
for _p in (SCRIPT_DIR, BROWSER_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import cli as cx_cli  # noqa: E402
import chaoxing_copilot as cx_cop  # noqa: E402
from client import ChaoxingError  # noqa: E402
from redact import REDACTED, redact_obj, redact_text, safe_identity_summary  # noqa: E402


FAKE_UID = "987654321"
FAKE_CPI = "123456789"
FAKE_NAME = "张三测试"
FAKE_SCHOOL = "测试农业科技大学"
FAKE_PHONE = "13800138000"
FAKE_COOKIE_VAL = "super_secret_vc3_value_xyz"
FAKE_TOKEN = "secret_ai_enc_token_999"
FAKE_PASSWORD = "MySecretPassword!42"


class RedactionModuleTests(unittest.TestCase):
    def test_redact_text_scrubs_sensitive_values(self) -> None:
        raw = (
            f"UID={FAKE_UID} cpi={FAKE_CPI} realname={FAKE_NAME} school={FAKE_SCHOOL}\n"
            f"Cookie: _uid={FAKE_UID}; vc3={FAKE_COOKIE_VAL}; JSESSIONID=sess_abc123\n"
            f"https://mooc2-ans.chaoxing.com/path?courseid=1001&cpi={FAKE_CPI}&userId={FAKE_UID}&aiEnc={FAKE_TOKEN}\n"
            f"phone={FAKE_PHONE} bare={FAKE_PHONE} password={FAKE_PASSWORD} cookie_count=5 logged_in=true"
        )
        out = redact_text(raw)
        for leak in (FAKE_UID, FAKE_CPI, FAKE_NAME, FAKE_SCHOOL, FAKE_PHONE, FAKE_COOKIE_VAL, FAKE_TOKEN, FAKE_PASSWORD, "sess_abc123"):
            self.assertNotIn(leak, out, msg=f"Leaked {leak!r} in:\n{out}")
        self.assertIn("courseid=1001", out)
        self.assertIn("cookie_count=5", out)
        self.assertIn("logged_in=true", out)
        self.assertIn(REDACTED, out)

    def test_redact_obj_preserves_course_names_but_scrubs_identity_names(self) -> None:
        payload = {
            "account": {
                "logged_in": True,
                "uid": FAKE_UID,
                "cpi": FAKE_CPI,
                "name": FAKE_NAME,
                "school": FAKE_SCHOOL,
                "final_url": f"https://passport2.chaoxing.com/mooc/accountManage?cpi={FAKE_CPI}",
            },
            "course": {
                "course_id": "20001",
                "name": "数据库综合实践",
                "enc": FAKE_TOKEN,
            },
            "cookies": f"_uid={FAKE_UID}; vc3={FAKE_COOKIE_VAL}",
        }
        red = redact_obj(payload)
        self.assertEqual(red["account"]["logged_in"], True)
        self.assertEqual(red["account"]["uid"], REDACTED)
        self.assertEqual(red["account"]["cpi"], REDACTED)
        self.assertEqual(red["account"]["name"], REDACTED)
        self.assertEqual(red["account"]["school"], REDACTED)
        self.assertNotIn(FAKE_CPI, red["account"]["final_url"])
        self.assertEqual(red["course"]["name"], "数据库综合实践")
        self.assertEqual(red["course"]["enc"], REDACTED)
        self.assertEqual(red["cookies"], REDACTED)

    def test_safe_identity_summary_strips_all_pii(self) -> None:
        info = {
            "logged_in": True,
            "uid": FAKE_UID,
            "cpi": FAKE_CPI,
            "name": FAKE_NAME,
            "school": FAKE_SCHOOL,
            "phone": FAKE_PHONE,
            "final_url": f"https://passport2.chaoxing.com/mooc/accountManage?uid={FAKE_UID}",
            "cookie_count": 7,
        }
        courses = [SimpleNamespace(name="数据库综合实践"), SimpleNamespace(name="软件工程")]
        summary = safe_identity_summary(info, courses=courses)
        blob = json.dumps(summary, ensure_ascii=False)
        for leak in (FAKE_UID, FAKE_CPI, FAKE_NAME, FAKE_SCHOOL, FAKE_PHONE):
            self.assertNotIn(leak, blob)
        self.assertEqual(summary["logged_in"], True)
        self.assertEqual(summary["session_valid"], True)
        self.assertEqual(summary["credential_present"], True)
        self.assertEqual(summary["course_count"], 2)
        self.assertEqual(summary["course_names"], ["数据库综合实践", "软件工程"])
        self.assertNotIn("uid", summary)
        self.assertNotIn("cpi", summary)
        self.assertNotIn("name", summary)
        self.assertNotIn("school", summary)


class CliRedactionAndCookieImportTests(unittest.TestCase):
    def _make_fake_client(self) -> SimpleNamespace:
        return SimpleNamespace(
            get_account_info=lambda: {
                "logged_in": True,
                "uid": FAKE_UID,
                "cpi": FAKE_CPI,
                "page_title": "账号管理",
                "name": FAKE_NAME,
                "school": FAKE_SCHOOL,
                "final_url": f"https://passport2.chaoxing.com/mooc/accountManage?uid={FAKE_UID}&cpi={FAKE_CPI}",
            },
            list_courses=lambda: [SimpleNamespace(name="数据库综合实践")],
            sync_cookies_from_cdp=lambda cdp_url=None, save=True: {
                "cdp_url": "http://127.0.0.1:9222",
                "cookie_count": 6,
                "uid": FAKE_UID,
                "logged_in_hint": True,
                "saved_to": "/tmp/mock-cookies.json",
            },
            login_password=lambda phone, password, save=True: {
                "status": True,
                "uid": FAKE_UID,
                "saved_to": "/tmp/mock-cookies.json",
            },
        )

    def test_whoami_sync_login_never_leak_pii_t16(self) -> None:
        fake = self._make_fake_client()
        with tempfile.TemporaryDirectory(prefix="cx-sec-out-") as tmp:
            out_file = Path(tmp) / "whoami.json"
            for as_json in (False, True):
                stdout = io.StringIO()
                with patch.object(cx_cli, "_client_with_cookies", return_value=fake), redirect_stdout(stdout):
                    rc = cx_cli.main(["whoami"] + (["--json"] if as_json else []))
                self.assertEqual(rc, 0)
                text = stdout.getvalue()
                for leak in (FAKE_UID, FAKE_CPI, FAKE_NAME, FAKE_SCHOOL):
                    self.assertNotIn(leak, text, msg=f"whoami leaked {leak!r}: {text}")
                self.assertIn("logged_in", text)
                self.assertIn("数据库综合实践", text)

            # File output (--out) must also be redacted
            stdout = io.StringIO()
            with patch.object(cx_cli, "_client_with_cookies", return_value=fake), redirect_stdout(stdout):
                rc = cx_cli.main(["whoami", "--json", "--out", str(out_file)])
            self.assertEqual(rc, 0)
            saved_text = out_file.read_text(encoding="utf-8")
            for leak in (FAKE_UID, FAKE_CPI, FAKE_NAME, FAKE_SCHOOL):
                self.assertNotIn(leak, saved_text)

            # sync-cookies
            stdout = io.StringIO()
            with patch.object(cx_cli, "ChaoxingClient", return_value=fake), redirect_stdout(stdout):
                rc = cx_cli.main(["sync-cookies"])
            self.assertEqual(rc, 0)
            self.assertNotIn(FAKE_UID, stdout.getvalue())
            self.assertIn("logged_in: true", stdout.getvalue())

            # login
            stdout = io.StringIO()
            with (
                patch.object(cx_cli, "ChaoxingClient", return_value=fake),
                patch.dict(os.environ, {"CHAOXING_PHONE": FAKE_PHONE, "CHAOXING_PASSWORD": FAKE_PASSWORD}),
                redirect_stdout(stdout),
            ):
                rc = cx_cli.main(["login", "--json"])
            self.assertEqual(rc, 0)
            for leak in (FAKE_UID, FAKE_PHONE, FAKE_PASSWORD):
                self.assertNotIn(leak, stdout.getvalue())

    def test_exception_logging_is_redacted_both_paths(self) -> None:
        boom = ChaoxingError(
            f"HTTP 500 for https://x.chaoxing.com?cpi={FAKE_CPI}&uid={FAKE_UID}&token={FAKE_TOKEN} "
            f"Cookie: vc3={FAKE_COOKIE_VAL} phone={FAKE_PHONE}"
        )
        stderr_cli = io.StringIO()
        with patch.object(cx_cli, "_client_with_cookies", side_effect=boom), redirect_stderr(stderr_cli):
            rc = cx_cli.main(["whoami"])
        self.assertEqual(rc, 1)
        for leak in (FAKE_UID, FAKE_CPI, FAKE_TOKEN, FAKE_COOKIE_VAL, FAKE_PHONE):
            self.assertNotIn(leak, stderr_cli.getvalue())

        stderr_cop = io.StringIO()
        with patch.object(cx_cop.cdp_client, "resolve_port", side_effect=RuntimeError(str(boom))), redirect_stderr(stderr_cop):
            rc = cx_cop.main(["status"])
        self.assertEqual(rc, 1)
        for leak in (FAKE_UID, FAKE_CPI, FAKE_TOKEN, FAKE_COOKIE_VAL, FAKE_PHONE):
            self.assertNotIn(leak, stderr_cop.getvalue())

    def test_import_cookies_stdin_file_and_legacy_header_warning(self) -> None:
        cli_path = str(SCRIPT_DIR / "cli.py")
        header = f"_uid={FAKE_UID}; vc3={FAKE_COOKIE_VAL}; JSESSIONID=sess_secret_99"
        with tempfile.TemporaryDirectory(prefix="cx-cookie-imp-") as tmp:
            tdir = Path(tmp)
            # 1) --cookie-stdin with raw Cookie header
            cookies_out = tdir / "stdin-cookies.json"
            p_stdin = subprocess.run(
                [sys.executable, cli_path, "--cookies", str(cookies_out), "import-cookies", "--cookie-stdin", "--json"],
                input=header,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(p_stdin.returncode, 0, msg=p_stdin.stderr)
            self.assertNotIn(FAKE_UID, p_stdin.stdout + p_stdin.stderr)
            self.assertNotIn(FAKE_COOKIE_VAL, p_stdin.stdout + p_stdin.stderr)
            self.assertNotIn("sess_secret_99", p_stdin.stdout + p_stdin.stderr)
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(cookies_out.stat().st_mode), 0o600)
            parsed = json.loads(p_stdin.stdout)
            self.assertEqual(parsed["cookie_count"], 3)
            self.assertTrue(parsed["credential_present"])
            self.assertNotIn("uid", parsed)

            # 2) --cookie-file with JSON
            src_json = tdir / "src.json"
            src_json.write_text(json.dumps({"_uid": FAKE_UID, "vc3": FAKE_COOKIE_VAL}), encoding="utf-8")
            out2 = tdir / "file-cookies.json"
            p_file = subprocess.run(
                [sys.executable, cli_path, "--cookies", str(out2), "import-cookies", "--cookie-file", str(src_json)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(p_file.returncode, 0, msg=p_file.stderr)
            self.assertNotIn(FAKE_UID, p_file.stdout + p_file.stderr)
            self.assertNotIn(FAKE_COOKIE_VAL, p_file.stdout + p_file.stderr)

            # 3) legacy --cookie-header warns on stderr and never echoes cookie values
            out3 = tdir / "hdr-cookies.json"
            p_hdr = subprocess.run(
                [sys.executable, cli_path, "--cookies", str(out3), "import-cookies", "--cookie-header", header],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(p_hdr.returncode, 0, msg=p_hdr.stderr)
            self.assertIn("SECURITY WARNING", p_hdr.stderr)
            self.assertIn("--cookie-stdin", p_hdr.stderr)
            self.assertIn("--cookie-file", p_hdr.stderr)
            self.assertNotIn(FAKE_UID, p_hdr.stdout + p_hdr.stderr)
            self.assertNotIn(FAKE_COOKIE_VAL, p_hdr.stdout + p_hdr.stderr)

            # 4) malformed JSON on stdin must NOT echo raw input
            bad_stdin = f'{{"vc3": "{FAKE_COOKIE_VAL}", broken'
            p_bad = subprocess.run(
                [sys.executable, cli_path, "--cookies", str(tdir / "bad.json"), "import-cookies", "--cookie-stdin", "--format", "json"],
                input=bad_stdin,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(p_bad.returncode, 1)
            self.assertNotIn(FAKE_COOKIE_VAL, p_bad.stdout + p_bad.stderr)


class UnifiedAuthGateTests(unittest.TestCase):
    def test_four_tier_gates_aligned_http_and_browser(self) -> None:
        cli_path = str(SCRIPT_DIR / "cli.py")
        cop_path = str(BROWSER_DIR / "chaoxing_copilot.py")

        http_refused = [
            # DRAFT requires --confirm-draft
            ["dowork-upload", "--url", "https://example.com/d", "--file", "a.xlsx"],
            ["dowork-upload", "--url", "https://example.com/d", "--file", "a.xlsx", "--ack-risk"],
            ["dowork-save-draft", "--url", "https://example.com/d", "--qid", "1"],
            ["dowork-save-draft", "--url", "https://example.com/d", "--qid", "1", "--ack-risk"],
            # SEND requires BOTH --auto-send AND --ack-risk
            ["dialogue-send", "--url", "https://example.com/s", "--record-uuid", "r1", "--text", "hi"],
            ["dialogue-send", "--url", "https://example.com/s", "--record-uuid", "r1", "--text", "hi", "--ack-risk"],
            ["dialogue-send", "--url", "https://example.com/s", "--record-uuid", "r1", "--text", "hi", "--auto-send"],
            # SUBMIT requires BOTH --confirm-submit AND --ack-risk
            ["dialogue-submit", "--url", "https://example.com/s", "--record-uuid", "r1"],
            ["dialogue-submit", "--url", "https://example.com/s", "--record-uuid", "r1", "--confirm-submit"],
            ["dialogue-submit", "--url", "https://example.com/s", "--record-uuid", "r1", "--ack-risk"],
        ]
        for args in http_refused:
            p = subprocess.run(
                [sys.executable, "-B", cli_path, *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(p.returncode, 2, msg=f"CLI args={args} rc={p.returncode} err={p.stderr}")

        browser_refused = [
            # DRAFT requires --confirm-draft
            ["ai-prefill", "--text", "hi"],
            ["dialogue-prefill", "--text", "hi"],
            ["work-prefill", "--qid", "1", "--text", "hi"],
            ["work-attach", "--qid", "1", "--file", "a.xlsx"],
            ["work-save-draft"],
            ["work-save-draft", "--ack-risk"],
            # SEND requires BOTH --auto-send AND --ack-risk
            ["ai-send", "--text", "hi"],
            ["ai-send", "--text", "hi", "--ack-risk"],
            ["ai-send", "--text", "hi", "--auto-send"],
            ["dialogue-send", "--text", "hi"],
            ["dialogue-send", "--text", "hi", "--ack-risk"],
            ["dialogue-send", "--text", "hi", "--auto-send"],
        ]
        for args in browser_refused:
            p = subprocess.run(
                [sys.executable, "-B", cop_path, *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(p.returncode, 2, msg=f"Copilot args={args} rc={p.returncode} err={p.stderr}")


class InstallMarkerSafetyTests(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "install.sh targets POSIX shells (macOS/Linux)")
    def test_install_sh_marker_protects_unmanaged_dirs_and_foreign_symlinks(self) -> None:
        install_sh = str(REPO_ROOT / "scripts" / "install.sh")
        with tempfile.TemporaryDirectory(prefix="nwafu-inst-test-") as tmp:
            tdir = Path(tmp)
            target = tdir / "nwafu-db-practicum"

            # 1) --copy writes ownership marker
            p_copy = subprocess.run(
                ["bash", install_sh, "--copy", "--target", str(target), "--skip-doctor"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(p_copy.returncode, 0, msg=p_copy.stderr)
            marker = target / ".nwafu-db-practicum-managed"
            self.assertTrue(marker.is_file())
            self.assertIn("skill=nwafu-db-practicum", marker.read_text(encoding="utf-8"))

            # 2) --uninstall removes managed copy cleanly
            p_un = subprocess.run(
                ["bash", install_sh, "--uninstall", "--target", str(target)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(p_un.returncode, 0, msg=p_un.stderr)
            self.assertFalse(target.exists())

            # 3) Unmarked dir with matching SKILL.md MUST NOT be overwritten or deleted
            target.mkdir(parents=True)
            (target / "SKILL.md").write_text("---\nname: nwafu-db-practicum\n---\n", encoding="utf-8")
            user_note = target / "my-local-edits.txt"
            user_note.write_text("do not delete", encoding="utf-8")

            p_over = subprocess.run(
                ["bash", install_sh, "--copy", "--target", str(target), "--skip-doctor"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(p_over.returncode, 1)
            self.assertIn(".nwafu-db-practicum-managed", p_over.stderr)
            self.assertTrue(user_note.is_file())

            p_del = subprocess.run(
                ["bash", install_sh, "--uninstall", "--target", str(target)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(p_del.returncode, 1)
            self.assertIn(".nwafu-db-practicum-managed", p_del.stderr)
            self.assertTrue(user_note.is_file())

            # 4) Foreign symlink MUST NOT be removed on uninstall
            foreign = tdir / "foreign-repo"
            foreign.mkdir()
            foreign_link = tdir / "link-target" / "nwafu-db-practicum"
            foreign_link.parent.mkdir(parents=True)
            foreign_link.symlink_to(foreign)

            p_sym = subprocess.run(
                ["bash", install_sh, "--uninstall", "--target", str(foreign_link)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(p_sym.returncode, 1)
            self.assertTrue(foreign_link.is_symlink())


if __name__ == "__main__":
    unittest.main()
