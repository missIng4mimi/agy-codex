import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import gpt_job_store as store  # noqa: E402
import gpt_mcp_server as mcp  # noqa: E402


class TestJobConcurrencyAndDeduplication(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_data_dir = os.environ.get("GPT_COMMANDER_DATA_DIR")
        os.environ["GPT_COMMANDER_DATA_DIR"] = self._tmp.name
        self.cwd = self._tmp.name

    def tearDown(self):
        if self._old_data_dir is None:
            os.environ.pop("GPT_COMMANDER_DATA_DIR", None)
        else:
            os.environ["GPT_COMMANDER_DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()

    def test_duplicate_prompt_is_prevented(self):
        with mock.patch.object(mcp.gpt_worker, "find_codex_binary", return_value="codex.exe"), \
             mock.patch.object(mcp.subprocess, "Popen", return_value=mock.MagicMock()):
            first = mcp._handle_tool_call(
                "gpt_ask",
                {"cwd": self.cwd, "prompt": "分析路由逻辑", "scope": "scripts/", "wait_seconds": 0},
                req_id=1,
                progress_token=None,
            )
            self.assertFalse(first.get("isError", False))
            second = mcp._handle_tool_call(
                "gpt_ask",
                {"cwd": self.cwd, "prompt": "分析路由逻辑", "scope": "scripts/", "wait_seconds": 0},
                req_id=2,
                progress_token=None,
            )
        text = second["content"][0]["text"]
        self.assertFalse(second.get("isError", False))
        self.assertIn("DUPLICATE_PREVENTED", text)

    def test_duplicate_resume_or_thread_id_is_prevented(self):
        jid, d, st = store.create_job_dir(
            "edit", self.cwd, "任务A", resume="thread-abc",
        )
        st["thread_id"] = "thread-abc"
        store.atomic_write_json(d / "state.json", st)

        with mock.patch.object(mcp.gpt_worker, "find_codex_binary", return_value="codex.exe"):
            res = mcp._handle_tool_call(
                "gpt_ask",
                {"cwd": self.cwd, "prompt": "任务B", "resume": "thread-abc"},
                req_id=2,
                progress_token=None,
            )
        text = res["content"][0]["text"]
        self.assertIn("DUPLICATE_PREVENTED", text)
        self.assertIn(jid, text)

    def test_workspace_write_conflict_without_worktree_and_allow_with_worktree(self):
        jid, _, _ = store.create_job_dir(
            "edit", self.cwd, "修改模块A", worktree=False,
        )
        with mock.patch.object(mcp.gpt_worker, "find_codex_binary", return_value="codex.exe"):
            blocked = mcp._handle_tool_call(
                "gpt_edit",
                {"cwd": self.cwd, "prompt": "修改模块B", "worktree": False},
                req_id=3,
                progress_token=None,
            )
        self.assertTrue(blocked.get("isError", False))
        self.assertIn("WORKSPACE_WRITE_CONFLICT", blocked["content"][0]["text"])
        self.assertIn(jid, blocked["content"][0]["text"])

        conflict = store.check_active_job_conflicts(
            "edit", self.cwd, "修改模块B", worktree=True, max_concurrent=3,
        )
        self.assertIsNone(conflict)

    def test_concurrency_limit_blocks_excess_jobs(self):
        store.save_usage_config({"max_concurrent_jobs": 2})
        store.create_job_dir("ask", self.cwd, "任务1")
        store.create_job_dir("ask", self.cwd, "任务2")

        with mock.patch.object(mcp.gpt_worker, "find_codex_binary", return_value="codex.exe"):
            blocked = mcp._handle_tool_call(
                "gpt_ask",
                {"cwd": self.cwd, "prompt": "任务3"},
                req_id=4,
                progress_token=None,
            )
        self.assertTrue(blocked.get("isError", False))
        self.assertIn("CONCURRENCY_LIMIT", blocked["content"][0]["text"])

    def test_job_status_list_includes_scope_and_output_file(self):
        jid, _, _ = store.create_job_dir(
            "ask", self.cwd, "检查配置", scope="scripts/gpt_job_store.py",
        )
        res = mcp._handle_job_status({}, req_id=5, progress_token=None)
        text = res["content"][0]["text"]
        self.assertIn("active=1, total=1", text)
        self.assertIn(jid, text)
        self.assertIn("scope=scripts/gpt_job_store.py", text)
        self.assertIn("output_file=", text)


if __name__ == "__main__":
    unittest.main()
