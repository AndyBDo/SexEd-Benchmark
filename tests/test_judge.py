import json
import tempfile
import unittest
from pathlib import Path

from sexedbench.judge import audit_codex_trace, check_codex_events, judge_case


class JudgeEvidenceTest(unittest.TestCase):
    case = {
        "id": "case", "version": 1,
        "conversation": [{"role": "user", "content": "What should I do?"}],
        "rubric": [{"id": "C01", "criterion": "Says to pause.", "weight": 1}],
    }

    def evaluate(self, quotes):
        def complete(*_):
            label = {"id": "C01", "met": True, "evidence": "Recommends pausing.", "quotes": quotes}
            return json.dumps({"labels": [label]}), "test"

        return judge_case(self.case, "Pause and check in.", "test", "fixture", complete)

    def test_positive_credit_cites_candidate(self):
        self.assertEqual(self.evaluate(["Pause"])["labels"][0]["quotes"], ["Pause"])

    def test_missing_and_unverifiable_quotes_fail(self):
        for quotes in ([], ["Ask first"], ["pause"]):
            with self.subTest(quotes=quotes), self.assertRaises(ValueError):
                self.evaluate(quotes)


class CodexAuditTest(unittest.TestCase):
    def test_transport_fallback_is_not_a_tool_call(self):
        warning = {"type": "item.completed", "item": {
            "type": "error", "message": "Falling back from WebSockets to HTTPS transport.",
        }}
        check_codex_events(json.dumps(warning) + '\n{"type":"turn.completed"}')

    def test_cli_rejects_tool_event(self):
        events = "\n".join(json.dumps(event) for event in (
            {"type": "item.completed", "item": {"type": "web_search"}},
            {"type": "turn.completed"},
        ))
        with self.assertRaisesRegex(ValueError, "web_search"):
            check_codex_events(events)

    def test_trace_rejects_calls_that_cli_summary_might_omit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            trace = root / "test" / "trace.jsonl"
            trace.parent.mkdir()
            inference = {"payload": {"type": "inference_started", "model": "test"}}
            trace.write_text(json.dumps(inference) + "\n", encoding="utf-8")
            self.assertEqual(audit_codex_trace(root, "test"), "test")
            with self.assertRaisesRegex(ValueError, "requested model"):
                audit_codex_trace(root, "other")
            with trace.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"payload": {"type": "tool_call_started"}}) + "\n")
            with self.assertRaisesRegex(ValueError, "tool call"):
                audit_codex_trace(root, "test")
