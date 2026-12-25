"""Regression tests for v3.6.0 routing and task granularity controls."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import gpt_job_store as store
import gpt_mcp_server as mcp
import gpt_preinvocation_hook as invocation
import gpt_pretool_hook as pretool


class IsolatedUsageConfig(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        env = patch.dict(os.environ, {"GPT_COMMANDER_DATA_DIR": temporary.name})
        env.start()
        self.addCleanup(env.stop)
        self.cfg = store.save_usage_config({
            "enforce_codex_read": True,
            "enforce_codex_edit": True,
            "enforce_codex_cmd": True,
            "max_direct_reads": 0,
            "max_hotfix_chars": 12,
            "granularity_mode": "warn",
            "max_prompt_chars": 1800,
            "max_subtasks_per_call": 3,
        })


class TestPretoolRouting(IsolatedUsageConfig):
    def decide(self, name, **args):
        return pretool.decide({
            "conversationId": self.id(),
            "toolCall": {"name": name, "args": args},
        })

    def assertDenied(self, result):
        self.assertEqual(result["decision"], "deny")
        self.assertIn("[AGY Codex 自动路由]", result["reason"])
        self.assertNotIn("1–3 个关联文件", result["reason"])

    def test_default_config_allows_gemini_edits_and_injects_light_guidance_on_code_intent(self):
        store.save_usage_config({})
        cfg = store.load_usage_config()
        self.assertFalse(cfg["enforce_codex_edit"])
        self.assertEqual(cfg["max_hotfix_chars"], 200)
        self.assertEqual(self.decide("read_file", Path="project/src/main.py"), {"decision": "allow"})
        self.assertEqual(self.decide("run_command", CommandLine="pytest"), {"decision": "allow"})
        self.assertEqual(
            self.decide("edit_file", Path="project/src/main.py", Target="a\nb", Replacement="c\nd"),
            {"decision": "allow"},
        )
        result = invocation.decide({"lastUserInput": "帮我重构这个模块", "workspacePaths": [str(self.root)]})
        message = result["injectSteps"][0]["systemMessage"]["systemMessage"]
        for expected in ("gpt_ask", "gpt_edit", "gpt_review", "自主判断"):
            self.assertIn(expected, message)
        for unexpected in ("95%+", "颗粒度", "1–3 个关联文件", "必须先切分"):
            self.assertNotIn(unexpected, message)

    def test_preinvocation_still_injects_guidance_when_enforce_flags_all_false(self):
        store.save_usage_config({
            "enforce_codex_read": False,
            "enforce_codex_edit": False,
            "enforce_codex_cmd": False,
        })
        result = invocation.decide({"lastUserInput": "帮我重构这个模块", "workspacePaths": [str(self.root)]})
        message = result["injectSteps"][0]["systemMessage"]["systemMessage"]
        for expected in ("gpt_ask", "gpt_edit", "gpt_review", "自主判断"):
            self.assertIn(expected, message)

    def test_first_source_read_is_denied(self):
        self.assertEqual(store.load_usage_config()["max_direct_reads"], 0)
        self.assertDenied(self.decide("read_file", Path="project/src/main.py"))

    def test_document_and_internal_source_reads_are_allowed(self):
        for path in ("project/docs/design.md", "project/README.md",
                     "project/.gemini/cache/main.py", r"project\.gemini\cache\main.py"):
            with self.subTest(path=path):
                self.assertEqual(self.decide("read_file", Path=path), {"decision": "allow"})

    def test_single_line_hotfix_up_to_twelve_characters_is_allowed(self):
        for length in (1, 11, 12):
            with self.subTest(length=length):
                self.assertEqual(self.decide(
                    "edit_file", Path="project/src/main.py",
                    Target="旧" * length, Replacement="新" * length,
                ), {"decision": "allow"})

    def test_hotfix_over_limit_or_multiline_is_denied(self):
        for target, replacement in (("x" * 13, "y"), ("x", "y" * 13),
                                    ("x\nz", "y"), ("x", "y\nz")):
            with self.subTest(target=target, replacement=replacement):
                self.assertDenied(self.decide(
                    "edit_file", Path="project/src/main.py",
                    Target=target, Replacement=replacement,
                ))

    def test_source_search_read_and_test_commands_are_denied(self):
        for command in ("rg TODO src", "cat src/main.py", "head -n 10 src/main.py",
                        "pytest", "pytest tests/test_main.py", "npm run build"):
            for key in ("CommandLine", "command"):
                with self.subTest(command=command, key=key):
                    self.assertDenied(self.decide("run_command", **{key: command}))

    def test_git_status_is_allowed(self):
        self.assertEqual(self.decide("run_command", CommandLine="git status"),
                         {"decision": "allow"})

    def test_source_directory_searches_are_denied(self):
        for name, args in (
            ("grep_search", {"SearchPath": "project/src", "Query": "TODO"}),
            ("grep_search", {"SearchPath": "project/src", "Includes": ["*.py"]}),
            ("find_by_name", {"SearchDirectory": "project/src", "Pattern": "*.py"}),
        ):
            with self.subTest(name=name, args=args):
                self.assertDenied(self.decide(name, **args))


class TestPreinvocationRouting(IsolatedUsageConfig):
    def test_non_code_inputs_skip_injection(self):
        for text in ("继续", "go on", "今天天气怎么样", "帮我总结一下这段话"):
            for workspaces in ([], [str(self.root)]):
                with self.subTest(text=text, workspaces=workspaces):
                    self.assertEqual(invocation.decide({
                        "lastUserInput": text, "workspacePaths": workspaces,
                    }), {})

    def test_code_intent_inputs_inject_light_guidance(self):
        for text in ("帮我重构这个模块", "查一下这个报错 bug", "请用 codex review 一下"):
            for workspaces in ([], [str(self.root)]):
                with self.subTest(text=text, workspaces=workspaces):
                    result = invocation.decide({
                        "lastUserInput": text, "workspacePaths": workspaces,
                    })
                    message = result["injectSteps"][0]["systemMessage"]["systemMessage"]
                    for expected in ("gpt_ask", "gpt_edit", "gpt_review", "自主判断"):
                        self.assertIn(expected, message)
                    for unexpected in ("95%+", "颗粒度", "scope", "acceptance", "不要自己连续"):
                        self.assertNotIn(unexpected, message)

    def test_acknowledgements_still_skip_injection(self):
        for text in ("好的", "ok", " OK! "):
            with self.subTest(text=text):
                self.assertIsNotNone(invocation.ACK_ONLY_PATTERN.match(text))
                self.assertEqual(invocation.decide({
                    "lastUserInput": text, "workspacePaths": [str(self.root)],
                }), {})


class TestGranularity(IsolatedUsageConfig):
    OVERSIZED = ("字" * 1801, "1. 调研\n2. 实现\n3. 测试\n4. 审查")

    def check(self, prompt, mode, allow_large_task=False, scope="", acceptance=""):
        return mcp._check_granularity(
            prompt, scope, acceptance, allow_large_task,
            dict(self.cfg, granularity_mode=mode),
        )

    def call(self, name, arguments):
        return mcp._handle_tool_call(name, arguments, req_id=1, progress_token=None)

    def test_warn_allows_each_limit_violation_with_reminder(self):
        for prompt in self.OVERSIZED:
            with self.subTest(length=len(prompt)):
                blocked, warning = self.check(prompt, "warn")
                self.assertIsNone(blocked)
                self.assertIn("[颗粒度提醒]", warning)

    def test_strict_blocks_each_limit_violation_and_requests_split(self):
        for prompt in self.OVERSIZED:
            with self.subTest(length=len(prompt)):
                blocked, warning = self.check(prompt, "strict")
                self.assertTrue(blocked["isError"])
                self.assertIn("[颗粒度拦截]", blocked["content"][0]["text"])
                self.assertIn("拆分", blocked["content"][0]["text"])
                self.assertEqual(warning, "")

    def test_explicit_override_allows_oversized_strict_tasks(self):
        for prompt in self.OVERSIZED:
            with self.subTest(length=len(prompt)):
                self.assertEqual(self.check(prompt, "strict", allow_large_task=True), (None, ""))

    def test_exact_limits_are_allowed(self):
        for mode in ("warn", "strict"):
            for prompt in ("字" * 1800, "1. 调研\n2. 实现\n3. 测试"):
                with self.subTest(mode=mode, length=len(prompt)):
                    self.assertEqual(self.check(prompt, mode), (None, ""))

    def test_metadata_does_not_count_towards_limits(self):
        self.assertEqual(self.check(
            "修复一个函数", "strict", scope="范围" * 1801,
            acceptance="1. 检查\n2. 检查\n3. 检查\n4. 检查",
        ), (None, ""))

    def test_off_disables_limits(self):
        for prompt in self.OVERSIZED:
            with self.subTest(length=len(prompt)):
                self.assertEqual(self.check(prompt, "off"), (None, ""))

    def test_dispatch_enforces_mode_and_returns_warning(self):
        for mode in ("warn", "strict"):
            store.save_usage_config(dict(self.cfg, granularity_mode=mode))
            for name in ("gpt_ask", "gpt_edit", "gpt_review"):
                for prompt in self.OVERSIZED:
                    for override in (False, True):
                        with self.subTest(mode=mode, name=name, length=len(prompt), override=override):
                            with patch.object(mcp, "_handle_start_job", return_value={
                                "content": [{"type": "text", "text": "started"}],
                            }) as start:
                                result = self.call(name, {
                                    "cwd": str(self.root), "prompt": prompt,
                                    "allow_large_task": override,
                                })
                            if mode == "strict" and not override:
                                start.assert_not_called()
                                self.assertTrue(result["isError"])
                                self.assertIn("拆分", result["content"][0]["text"])
                            else:
                                start.assert_called_once()
                                self.assertFalse(result.get("isError", False))
                                text = result["content"][0]["text"]
                                self.assertIn("started", text)
                                self.assertEqual("[颗粒度提醒]" in text, mode == "warn" and not override)

    def test_scope_and_acceptance_are_in_dispatched_prompt(self):
        for name in ("gpt_ask", "gpt_edit", "gpt_review"):
            with self.subTest(name=name):
                arguments = {
                    "cwd": str(self.root), "prompt": "修复路由边界条件",
                    "scope": "  scripts/gpt_pretool_hook.py  ",
                    "acceptance": "  单元测试全部通过  ",
                }
                original = dict(arguments)
                with patch.object(mcp, "_handle_start_job", return_value={
                    "content": [{"type": "text", "text": "started"}],
                }) as start:
                    self.call(name, arguments)
                start.assert_called_once()
                dispatched_name, dispatched = start.call_args.args
                self.assertEqual(dispatched_name, name)
                self.assertIn("【范围边界】scripts/gpt_pretool_hook.py", dispatched["prompt"])
                self.assertIn("【验收标准】单元测试全部通过", dispatched["prompt"])
                self.assertIn(original["prompt"], dispatched["prompt"])
                self.assertEqual(arguments, original)


if __name__ == "__main__":
    unittest.main()
