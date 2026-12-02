"""Tests for looprunner tools (unittest, no pytest needed)."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import tools


class TestLoopRunner(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        tools._STATE_DIR = self.tmp / "looprunner"
        tools._STATE_FILE = self.tmp / "looprunner" / "loops.json"
        tools._STATE_DIR.mkdir(parents=True, exist_ok=True)
        self._real_cron_create = tools._cron_create
        tools._cron_create = lambda argv, timeout=30: (None, "disabled in tests")
        self._real_approve = tools._approve_command
        tools._approve_command = lambda repo, command, purpose: (True, "tests approve")

    def tearDown(self):
        tools._cron_create = self._real_cron_create
        tools._approve_command = self._real_approve

    def _repo(self):
        r = self.tmp / "repo"
        r.mkdir(exist_ok=True)
        return r

    def test_loop_start_requires_repo_path(self):
        res = json.loads(tools.loop_start({}, **{}))
        self.assertIn("error", res)

    def test_loop_start_rejects_missing_repo(self):
        res = json.loads(tools.loop_start({"repo_path": "/nonexistent/path"}, **{}))
        self.assertIn("error", res)

    def test_loop_start_creates_loop(self):
        repo = self._repo()
        res = json.loads(tools.loop_start({"repo_path": str(repo), "verify_cmd": "echo ok"}, **{}))
        self.assertEqual(res["status"], "running")
        self.assertIn("loop_id", res)

    def test_loop_status_no_loops(self):
        res = json.loads(tools.loop_status({}, **{}))
        self.assertIn("error", res)

    def test_loop_status_after_start(self):
        repo = self._repo()
        start = json.loads(tools.loop_start({"repo_path": str(repo)}, **{}))
        status = json.loads(tools.loop_status({"loop_id": start["loop_id"]}, **{}))
        self.assertEqual(status["loop_id"], start["loop_id"])
        self.assertEqual(status["round"], 0)

    def test_loop_tick_pass(self):
        repo = self._repo()
        start = json.loads(tools.loop_start({"repo_path": str(repo), "verify_cmd": "python -c \"print(42)\""}, **{}))
        tick = json.loads(tools.loop_tick({"loop_id": start["loop_id"]}, **{}))
        self.assertEqual(tick["result"], "PASS")
        self.assertEqual(tick["round"], 1)

    def test_loop_tick_fail(self):
        repo = self._repo()
        start = json.loads(tools.loop_start({"repo_path": str(repo), "verify_cmd": "python -c \"import sys; sys.exit(1)\"", "auto_fix": False}, **{}))
        tick = json.loads(tools.loop_tick({"loop_id": start["loop_id"]}, **{}))
        self.assertEqual(tick["result"], "FAIL")
        # A round advances on every attempt, failure included, so the loop
        # stays running until the attempt budget is exhausted.
        self.assertEqual(tick["round"], 1)
        self.assertEqual(tick["status"], "running")

    def test_loop_tick_deadline(self):
        repo = self._repo()
        start = json.loads(tools.loop_start({"repo_path": str(repo), "verify_cmd": "echo ok", "deadline": "2020-01-01T00:00:00+00:00"}, **{}))
        tick = json.loads(tools.loop_tick({"loop_id": start["loop_id"]}, **{}))
        self.assertEqual(tick["status"], "completed")
        self.assertEqual(tick["reason"], "deadline passed")

    def test_loop_tick_max_rounds(self):
        repo = self._repo()
        start = json.loads(tools.loop_start({"repo_path": str(repo), "verify_cmd": "echo ok", "max_rounds": 1}, **{}))
        tick = json.loads(tools.loop_tick({"loop_id": start["loop_id"]}, **{}))
        self.assertEqual(tick["result"], "PASS")
        self.assertEqual(tick["status"], "completed")
        self.assertEqual(tick["reason"], "goal achieved")

    def test_loop_pause_resume_stop(self):
        repo = self._repo()
        start = json.loads(tools.loop_start({"repo_path": str(repo)}, **{}))
        lid = start["loop_id"]
        self.assertEqual(json.loads(tools.loop_pause({"loop_id": lid}, **{}))["status"], "paused")
        self.assertEqual(json.loads(tools.loop_resume({"loop_id": lid}, **{}))["status"], "running")
        self.assertEqual(json.loads(tools.loop_stop({"loop_id": lid}, **{}))["status"], "stopped")


class TestApprovalGate(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        tools._STATE_DIR = self.tmp / "looprunner"
        tools._STATE_FILE = self.tmp / "looprunner" / "loops.json"
        tools._STATE_DIR.mkdir(parents=True, exist_ok=True)
        self._real_cron_create = tools._cron_create
        tools._cron_create = lambda argv, timeout=30: (None, "disabled in tests")
        self.repo = self.tmp / "repo"
        self.repo.mkdir(exist_ok=True)
        self.old_ctx = tools._ctx
        tools._ctx = None

    def tearDown(self):
        tools._ctx = self.old_ctx
        tools._cron_create = self._real_cron_create

    def test_no_private_allowlist_or_card_grant_paths(self):
        source = Path(tools.__file__).read_text(encoding="utf-8")
        for forbidden in ("load_permanent_allowlist", "save_permanent_allowlist",
                          "tools.approval", "approval_context",
                          "_card_decision", "_record_approval"):
            self.assertNotIn(forbidden, source, forbidden)

    def test_loop_approve_is_not_a_model_tool_but_slash_command_is(self):
        root = Path(tools.__file__).parent
        init = (root / "__init__.py").read_text(encoding="utf-8")
        manifest = (root / "plugin.yaml").read_text(encoding="utf-8")
        self.assertNotIn('"loop_approve": _wrap', init)
        self.assertNotIn('"loop_approve": schemas.LOOP_APPROVE', init)
        self.assertNotIn("  - loop_approve\n", manifest)
        self.assertIn('ctx.register_command("loop_approve"', init)

    def test_grant_lives_in_plugin_state_and_is_honoured(self):
        command = "echo approved"
        out = json.loads(tools.loop_approve({
            "repo_path": str(self.repo), "command": command,
        }))
        self.assertTrue(out["approved"])
        grant_file = self.tmp / "looprunner" / "approvals.json"
        self.assertTrue(grant_file.exists())
        grants = json.loads(grant_file.read_text(encoding="utf-8"))["grants"]
        self.assertIn(out["rule_key"], grants)
        ok, detail = tools._approve_command(str(self.repo), command, "verify")
        self.assertTrue(ok)
        self.assertIn("/loop_approve", detail)

    def test_cron_refuses_unapproved_command_and_card_grants_nothing(self):
        class _Cron:
            def current_cron_execution(self):
                return object()
        tools._ctx = _Cron()
        captured = {}
        original = tools._kanban_create

        def fake_create(title, body, **kwargs):
            captured.update(title=title, body=body, kwargs=kwargs)
            return "t_test", "ok"
        tools._kanban_create = fake_create
        try:
            ok, detail = tools._approve_command(str(self.repo), "echo secret", "verify")
        finally:
            tools._kanban_create = original
        self.assertFalse(ok)
        self.assertIn("/loop_approve", detail)
        self.assertIn("/loop_approve", captured["body"])
        self.assertNotIn("--goal", captured["kwargs"])
        self.assertNotIn("assignee", captured["kwargs"])

    def test_pre_tool_call_escalates_loop_start(self):
        verdict = tools.escalate_tool_call("loop_start", {
            "repo_path": str(self.repo), "verify_cmd": "echo ok",
        })
        self.assertEqual(verdict["action"], "approve")
        self.assertEqual(verdict["rule_key"],
                         tools._rule_key_for(str(self.repo), "echo ok"))
        self.assertIn("echo ok", verdict["message"])
        self.assertIsNone(tools.escalate_tool_call("loop_status", {}))
        # Adding a distinct goal command must change the rule key.
        both = tools.escalate_tool_call("loop_start", {
            "repo_path": str(self.repo), "verify_cmd": "echo ok",
            "goal_cmd": "echo goal",
        })
        self.assertNotEqual(both["rule_key"], verdict["rule_key"])


    def test_empty_repo_path_is_rejected(self):
        # No implicit cwd fallback: the hook must see the repo it approves.
        res = json.loads(tools.loop_start({}, **{}))
        self.assertIn("error", res)
        self.assertIn("repo_path", res["error"])

    def test_hook_sees_config_sourced_command(self):
        class _Ctx:
            def get_config(self, key, default=None):
                return {"verify_cmd": "echo CONFIG"}.get(key, default)

            def current_cron_execution(self):
                return None
        tools._ctx = _Ctx()
        verdict = tools.escalate_tool_call("loop_start", {
            "repo_path": str(self.repo),
        })
        self.assertIsNotNone(verdict)
        self.assertIn("echo CONFIG", verdict["message"])

    def test_hook_exception_blocks_loop_start(self):
        # The package needs its PARENT on sys.path, not the plugin dir itself.
        sys.path.insert(0, str(Path(tools.__file__).parent.parent))
        import looprunner
        original = looprunner.tools.escalate_tool_call

        def boom(tool_name, args):
            raise RuntimeError("hook broken")
        looprunner.tools.escalate_tool_call = boom
        try:
            verdict = looprunner._on_pre_tool_call("loop_start", {
                "repo_path": str(self.repo), "verify_cmd": "echo ok",
            }, "test-task")
        finally:
            looprunner.tools.escalate_tool_call = original
        self.assertEqual(verdict["action"], "block")

    def test_grant_added_after_start_is_honoured_by_runner(self):
        command = "echo granted"
        tools.loop_approve({"repo_path": str(self.repo), "command": command})
        passed, output, _dur = tools._run_verify({
            "verify_cmd": command,
            "repo_path": str(self.repo),
            "command_approved": False,
            "verify_timeout": 30,
        })
        self.assertTrue(passed, output)

    def test_unapproved_command_refused_when_not_escalated(self):
        # No grant, no cron, and the hook never escalated: must refuse.
        tools._ESCALATED_KEYS.set(frozenset())
        tools._ctx = None
        ok, detail = tools._approve_command(str(self.repo), "unseen cmd", "verify")
        self.assertFalse(ok)
        self.assertIn("not the command shown", detail.lower())

    def test_only_the_escalated_command_is_accepted(self):
        tools._ctx = None
        tools.escalate_tool_call("loop_start", {
            "repo_path": str(self.repo), "verify_cmd": "shown cmd",
        })
        # The escalated command is approved...
        ok, detail = tools._approve_command(str(self.repo), "shown cmd", "verify")
        self.assertTrue(ok, detail)
        self.assertIn("pre_tool_call", detail)
        # ...but a different one is refused, even though the user approved once.
        ok2, detail2 = tools._approve_command(str(self.repo), "other cmd", "verify")
        self.assertFalse(ok2)
        self.assertIn("not the command shown", detail2.lower())

    def test_config_command_is_approved_and_detection_variant_is_not(self):
        # Config says `echo CONFIG`; the hook escalates that. A differently
        # auto-detected command must NOT be treated as approved.
        class _Ctx:
            def get_config(self, key, default=None):
                return {"verify_cmd": "echo CONFIG"}.get(key, default)

            def current_cron_execution(self):
                return None
        tools._ctx = _Ctx()
        verdict = tools.escalate_tool_call("loop_start", {
            "repo_path": str(self.repo),
        })
        self.assertIn("echo CONFIG", verdict["message"])
        ok, detail = tools._approve_command(str(self.repo), "echo CONFIG", "verify")
        self.assertTrue(ok, detail)
        ok2, detail2 = tools._approve_command(
            str(self.repo), "python -m pytest --detected", "verify")
        self.assertFalse(ok2)


if __name__ == "__main__":
    unittest.main()
