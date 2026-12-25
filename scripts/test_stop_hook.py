import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import gpt_stop_hook as hook


class StopHookTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.dict(os.environ, GPT_COMMANDER_DATA_DIR=temp.name))
        self.root = Path(temp.name)
        self.path = self.root / "stop_guard_owners.json"
        self.payload = dict(hookEventName="Stop", conversationId="main",
                            terminationReason="NO_TOOL_CALL", fullyIdle=True,
                            executionNum=1, workspacePaths=[temp.name])
        self.job = dict(job_id="b", status="running", worker_pid=os.getpid(),
                        cwd=str(self.root / "project"))
        self.jobs = self.enterContext(patch.object(
            hook.store, "list_job_states", return_value=[self.job]))

    def pre(self, name="mcp_agy-codex_gpt_ask", conv="main", **args):
        result = hook.handle_hook(dict(hookEventName="PreToolUse", conversationId=conv,
                                       toolCall=dict(name=name, args=args)))
        self.assertEqual(result, {})

    def stop(self, **changes):
        return hook.handle_hook({**self.payload, **changes})

    def test_wrapped_edit(self):
        self.pre("call_mcp_tool", ToolName="gpt_edit")
        self.assertEqual(self.stop()["decision"], "continue")
        self.jobs.assert_called_once_with(limit=2**31, reconcile=True)

    def test_direct_ask_and_default_event(self):
        self.pre()
        del self.payload["hookEventName"]
        self.assertEqual(self.stop()["decision"], "continue")

    def test_unregistered_child(self):
        self.pre()
        self.assertEqual(self.stop(conversationId="image-generator"), {})
        self.jobs.assert_not_called()

    def test_missing_conversation(self):
        self.pre(conv=" ")
        self.assertFalse(self.path.exists())
        self.pre()
        del self.payload["conversationId"]
        self.assertEqual(self.stop(), {})

    def test_limit_and_status_reset(self):
        self.pre()
        for _ in range(3):
            self.assertEqual(self.stop()["decision"], "continue")
        self.pre("gpt_review")
        self.assertEqual(self.stop(), {})
        self.pre("call_mcp_tool", tool_name=" GPT_JOB_STATUS ")
        self.assertEqual(self.stop()["decision"], "continue")

    def test_counts_follow_sorted_job_set(self):
        self.pre()
        self.jobs.return_value.append(dict(self.job, job_id="a"))
        for _ in range(3):
            self.jobs.return_value.reverse()
            self.assertEqual(self.stop()["decision"], "continue")
        self.assertEqual(self.stop(), {})
        self.jobs.return_value.pop()
        self.assertEqual(self.stop()["decision"], "continue")

    def test_unrelated_tools(self):
        self.pre("call_mcp_tool", ToolName="other_gpt_edit")
        self.pre("image-generator")
        self.assertFalse(self.path.exists())
        self.assertEqual(self.stop(), {})

    def test_stop_boundaries(self):
        self.pre()
        for changes in (dict(fullyIdle=False), dict(terminationReason="OTHER"),
                        dict(executionNum=12), dict(workspacePaths=[]),
                        dict(workspacePaths=[str(self.root / "other")])):
            with self.subTest(changes=changes):
                self.assertEqual(self.stop(**changes), {})
        with patch.object(hook.store, "is_pid_alive", return_value=False):
            self.assertEqual(self.stop(), {})
        self.job["status"] = "completed"
        self.assertEqual(self.stop(), {})

    def test_expired_owner(self):
        with patch.object(hook.time, "time", return_value=1):
            self.pre()
        self.assertEqual(self.stop(), {})
        self.pre(conv="new")
        self.assertEqual(list(json.loads(self.path.read_text())["owners"]), ["new"])

    def test_corrupt_file(self):
        self.path.write_text("{", encoding="utf-8")
        self.assertEqual(self.stop(), {})
        self.pre()
        self.assertEqual(self.stop()["decision"], "continue")
