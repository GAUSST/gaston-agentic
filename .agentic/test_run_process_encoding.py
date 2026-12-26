"""Regression tests for UTF-8 subprocess output and resilient stream readers."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import eng


class RunProcessEncodingTests(unittest.TestCase):
    def test_builder_deadline_and_completion_subscription_have_matching_budgets(self):
        import task_runtime
        self.assertGreater(task_runtime.BUILDER_PROVIDER_TIMEOUT_SECONDS,1800)
        self.assertGreater(task_runtime.BUILDER_WAIT_SECONDS,task_runtime.BUILDER_PROVIDER_TIMEOUT_SECONDS)
        self.assertGreater(task_runtime.MCP_TOOL_TIMEOUT_SECONDS,task_runtime.BUILDER_WAIT_SECONDS)

    def _run_ai_child(self, code, stdin=None):
        with tempfile.TemporaryDirectory(prefix="gaston-utf8-") as td:
            root = Path(td)
            output = root / "worker.log"
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            with (
                patch.object(eng, "project_state_name", return_value="project"),
                patch.object(eng.SESSIONS, "record_child"),
            ):
                result = eng.run_process(
                    [sys.executable, "-c", code],
                    output,
                    stdin=stdin,
                    timeout=10,
                    cwd=root,
                    ai=True,
                    env=env,
                )
            log = output.read_text(encoding="utf-8")
            return result, log

    def test_codex_usage_limit_diagnostics_do_not_echo_provider_payload(self):
        message = "You've hit your usage limit. Visit https://chatgpt.com/settings/usage or try again at 3:48 AM. private marker"
        events = [
            {"type": "error", "message": message},
            {"type": "turn.failed", "error": {"message": message}},
        ]
        for event in events:
            with self.subTest(event_type=event["type"]):
                line = json.dumps(event)
                details = eng.codex_usage_limit_in_output(line)
                self.assertEqual(details, {"retry_hint": "3:48 AM"})
                summary = eng.format_stream_line(line, ai=True)
                self.assertIn("provider usage limit reached", summary)
                self.assertIn("3:48 AM", summary)
                self.assertNotIn("private marker", summary)
                self.assertNotIn("https://", summary)
                path = Path("bootstrap-codex-reviewer.json")
                failure = eng.codex_usage_limit_failure(
                    details, session_role="reviewer", session_preserved=True,
                    path=path, log=path.with_suffix(".log"))
                for expected in ("Engineering Lead", "3:48 AM", "Existing session preserved.",
                                 "https://chatgpt.com/settings/usage", "Run dev again",
                                 "bootstrap-codex-reviewer.log", "no timezone inferred"):
                    self.assertIn(expected, failure)
                self.assertNotIn("private marker", failure)

    def test_codex_quota_diagnostics_ignore_other_events_and_malformed_data(self):
        events = [
            {"type": "item.completed", "item": {"type": "error", "message": "usage limit"}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "usage limit"}},
            {"type": "error", "message": "authentication failed"},
            {"type": "turn.failed", "error": {"message": None}},
            {"type": "error", "message": ["usage limit"]},
            None, [],
        ]
        stdout = "not JSON\n" + "\n".join(json.dumps(event) for event in events)
        self.assertIsNone(eng.codex_usage_limit_in_output(stdout))
        self.assertEqual(eng.format_stream_line(json.dumps(events[2]), ai=True),
                         "agent reported an error; inspect the log")

    def test_codex_quota_failed_child_preserves_thread_and_log(self):
        thread_id = "12345678-1234-5678-9abc-123456789abc"
        events = [
            {"type": "thread.started", "thread_id": thread_id},
            {"type": "item.completed", "item": {"type": "error",
             "message": "[features].multi_agent is deprecated"}},
            {"type": "error", "message": "You've hit your usage limit."},
            {"type": "turn.failed", "error": {"message": "You've hit your usage limit."}},
        ]
        payload = "\n".join(json.dumps(event) for event in events) + "\n"
        terminal = io.StringIO()
        with redirect_stdout(terminal):
            result, log = self._run_ai_child(
                "import sys; sys.stdout.write(" + repr(payload) + "); sys.exit(1)")
        self.assertEqual(terminal.getvalue().count("provider usage limit reached"), 1)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(eng.extract_codex_thread(result.stdout), thread_id)
        self.assertEqual(eng.codex_usage_limit_in_output(result.stdout), {"retry_hint": None})
        failure = eng.codex_usage_limit_failure(
            {"retry_hint": None}, session_role="builder", session_preserved=False,
            path=Path("review.json"), log=Path("review-attempt.log"))
        self.assertIn("Builder", failure)
        self.assertIn("did not report a recognizable retry time", failure)
        self.assertIn("No registered session created", failure)
        self.assertIn("review-attempt.log", failure)
        self.assertNotIn("Run dev again", failure)
        self.assertIn("[features].multi_agent is deprecated", log)
        self.assertIn("You've hit your usage limit.", log)

    def test_ai_stdout_and_stderr_are_decoded_as_utf8(self):
        stdout = "Codex: \u009d — café — 東京 — 😀"
        stderr = "diagnostic: naïve façade — 😀"
        code = (
            "import sys; "
            f"sys.stdout.buffer.write({(stdout + chr(10)).encode('utf-8')!r}); "
            f"sys.stderr.buffer.write({(stderr + chr(10)).encode('utf-8')!r}); "
            "sys.stdout.flush(); sys.stderr.flush()"
        )

        result, log = self._run_ai_child(code)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, stdout + "\n")
        self.assertEqual(result.stderr, stderr + "\n")
        self.assertIn(stdout, log)
        self.assertIn("[stderr] " + stderr, log)

    def test_ai_stdin_is_encoded_as_utf8(self):
        prompt = "Prompt: \u009d — café — 東京 — 😀"
        code = (
            "import sys; "
            "payload = sys.stdin.read(); "
            "sys.stdout.buffer.write(payload.encode('utf-8')); "
            "sys.stdout.flush()"
        )

        result, _ = self._run_ai_child(code, stdin=prompt)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, prompt)

    def test_large_codex_json_stream_preserves_thread_and_completed_result(self):
        thread_id = "12345678-1234-5678-9abc-123456789abc"
        message = "\u009d — café — 東京 — 😀" * 8192
        code = (
            "import json, sys; "
            f"events = [{{'type': 'thread.started', 'thread_id': {thread_id!r}}}, "
            "{'type': 'item.completed', 'item': {'type': 'agent_message', "
            "'text': ('\\u009d — café — 東京 — 😀' * 8192)}}, "
            "{'type': 'turn.completed'}]; "
            "sys.stderr.buffer.write(('diagnostic — ' * 8192 + '\\n').encode('utf-8')); "
            "sys.stderr.flush(); "
            "sys.stdout.buffer.write(('\\n'.join(json.dumps(e, ensure_ascii=False) "
            "for e in events) + '\\n').encode('utf-8')); sys.stdout.flush()"
        )
        result, log = self._run_ai_child(code)
        self.assertEqual(result.returncode, 0, result.stderr[:200])
        self.assertEqual(eng.extract_codex_thread(result.stdout), thread_id)
        events = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(events[1]["item"]["text"], message)
        self.assertEqual(events[-1]["type"], "turn.completed")
        self.assertEqual(result.stderr, "diagnostic — " * 8192 + "\n")
        self.assertIn(message, log)

    def test_invalid_utf8_byte_is_replaced_instead_of_killing_reader(self):
        invalid_bytes = b"bad:\x9d\n"
        code = "import sys; sys.stdout.buffer.write(" + repr(invalid_bytes) + "); sys.stdout.flush()"
        result, _ = self._run_ai_child(code)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "bad:\ufffd\n")

    def test_unexpected_reader_error_stops_child_and_is_reported(self):
        class BrokenStream:
            def __iter__(self):
                raise OSError("simulated pipe read failure")

            def close(self):
                pass

        class EmptyStream:
            def __iter__(self):
                return iter(())

            def close(self):
                pass

        class FakeProcess:
            pid = 123
            stdin = None
            stdout = BrokenStream()
            stderr = EmptyStream()
            returncode = 0

            def poll(self):
                return None

            def wait(self, timeout=None):
                return self.returncode

        process = FakeProcess()

        def stop_child(child, **kwargs):
            child.returncode = -9

        with tempfile.TemporaryDirectory(prefix="gaston-reader-") as td:
            root = Path(td)
            output = root / "worker.log"
            with (
                patch.object(eng, "project_state_name", return_value="project"),
                patch.object(eng.subprocess, "Popen", return_value=process),
                patch("task_runtime.stop_owned_process", side_effect=stop_child) as stop,
            ):
                result = eng.run_process(
                    ["fake-provider"],
                    output,
                    timeout=5,
                    cwd=root,
                    ai=False,
                )

            self.assertEqual(result.returncode, -9)
            self.assertIn("STREAM READ ERROR", result.stderr)
            self.assertIn("simulated pipe read failure", result.stderr)
            stop.assert_called_once()


if __name__ == "__main__":
    unittest.main()
