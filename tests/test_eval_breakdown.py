"""Tests for the eval report's per-source token breakdown (`evals/breakdown.py`)."""

from __future__ import annotations

import csv
import io
import json
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import eval as harness  # noqa: E402 -- needs the sys.path inserts above

from evals import breakdown as bd  # noqa: E402 -- needs the sys.path inserts above


def _usage(fresh: int, created: int, read: int, output: int = 5) -> dict:
    return {
        "input_tokens": fresh,
        "cache_creation_input_tokens": created,
        "cache_read_input_tokens": read,
        "output_tokens": output,
    }


def _assistant(mid: str, usage: dict, *blocks: dict) -> dict:
    return {"type": "assistant", "message": {"id": mid, "usage": usage, "content": list(blocks)}}


def _bash(tool_id: str, command: str) -> dict:
    return {"type": "tool_use", "id": tool_id, "name": "Bash", "input": {"command": command}}


def _result(tool_id: str, text: str) -> dict:
    block = {"type": "tool_result", "tool_use_id": tool_id, "content": text}
    return {"type": "user", "message": {"content": [block]}}


LISTING = ".claude/hooks/roster.py:3:MAX = 4096\nsrc/app.py:9:x = 4096\n"
COMMIT_OUT = "ruff check .\nAll checks passed!\n[main 1a2b] fix\n"
PYTEST_OUT = "1 passed in 0.01s\n"


def _claude(result_context: int) -> str:
    """Three responses (contexts 100, 160, 250); the first is split over two events."""
    events = [
        _assistant("m1", _usage(10, 90, 0), {"type": "text", "text": "hi"}),
        _assistant("m1", _usage(10, 90, 0), _bash("t1", "rg 4096")),
        _result("t1", LISTING),
        _assistant("m2", _usage(5, 55, 100), _bash("t2", "git commit -m fix")),
        _result("t2", COMMIT_OUT),
        _assistant("m3", _usage(5, 85, 160), _bash("t3", "pytest -q tests")),
        _result("t3", PYTEST_OUT),
        {"type": "result", "usage": _usage(result_context, 0, 0, 40)},
    ]
    return "\n".join(json.dumps(event) for event in events)


class ClassifyTests(unittest.TestCase):
    def test_search_hits_in_installed_trees_split_from_project_hits(self):
        self.assertEqual(
            bd.classify("Bash", "rg 4096", LISTING),
            {"installed_listing": 37, "other": 22},
        )

    def test_commit_hook_lines_are_hook_and_the_rest_other(self):
        self.assertEqual(
            bd.classify("Bash", "git commit -m fix", COMMIT_OUT),
            {"hook": 32, "other": 16},
        )

    def test_read_naming_an_installed_path_is_wholly_installed_read(self):
        text = "line\n.claude/x\n"
        self.assertEqual(
            bd.classify("Bash", "sed -n 1,80p .agents/skills/a/SKILL.md", text),
            {"installed_read": len(text)},
        )

    def test_gate_project_read_and_other_tools(self):
        self.assertEqual(bd.classify("Bash", "uv run pytest -q", "ok\n"), {"gate": 3})
        self.assertEqual(bd.classify("Bash", "cat src/app.py", "x\n"), {"project_read": 2})
        self.assertEqual(bd.classify("Write", "", "written"), {"other": 7})


def _found(breakdown: bd.Breakdown | None) -> bd.Breakdown:
    assert breakdown is not None, "the transcript yielded no breakdown"
    return breakdown


class ClaudeBreakdownTests(unittest.TestCase):
    def test_reads_each_response_once(self):
        found = _found(bd.claude_breakdown(_claude(510)))
        self.assertEqual(found.initial_context, 100)
        self.assertEqual(found.turns, 3)
        self.assertEqual(found.growth_per_turn, 75.0)
        self.assertEqual(
            found.chars,
            {
                "hook": 32,
                "installed_listing": 37,
                "installed_read": 0,
                "gate": len(PYTEST_OUT),
                "project_read": 0,
                "other": 38,
            },
        )

    def test_usage_sum_check_matches_and_mismatches(self):
        self.assertIs(_found(bd.claude_breakdown(_claude(510))).usage_sums_match, True)
        self.assertIs(_found(bd.claude_breakdown(_claude(999))).usage_sums_match, False)


class CodexBreakdownTests(unittest.TestCase):
    def _codex(self, item: dict) -> str:
        events = [
            {"type": "item.completed", "item": item},
            {"type": "turn.completed", "usage": {"input_tokens": 9, "output_tokens": 3}},
        ]
        return "\n".join(json.dumps(event) for event in events)

    def test_command_output_classified_and_response_fields_absent(self):
        item = {"type": "command_execution", "command": "rg 4096", "aggregated_output": LISTING}
        found = _found(bd.codex_breakdown(self._codex(item)))
        chars = found.chars
        assert chars is not None, "command output was not classified"
        self.assertEqual((chars["installed_listing"], chars["other"]), (37, 22))
        self.assertIsNone(found.initial_context)
        self.assertIsNone(found.turns)
        self.assertIsNone(found.usage_sums_match)

    def test_missing_aggregated_output_leaves_chars_unknown(self):
        found = _found(
            bd.codex_breakdown(self._codex({"type": "command_execution", "command": "ls"}))
        )
        self.assertIsNone(found.chars)


class AgyBreakdownTests(unittest.TestCase):
    #: The live capture the harness tests share (`tests/test_eval_harness.py`).
    STREAM = (REPO_ROOT / "tests" / "fixtures" / "agy-stream.jsonl").read_text(encoding="utf-8")
    CAT_OUTPUT = "Command exited with code 0.\n\nCommand output:\nbeta\r\n"

    def test_each_finished_response_is_one_turn_with_cache_reads_in_its_context(self):
        found = _found(bd.agy_breakdown(self.STREAM))
        # Responses 1, 3, 5, 7: input plus cache reads.
        self.assertEqual(found.initial_context, 9866)
        self.assertEqual(found.turns, 4)
        self.assertEqual(found.growth_per_turn, (2143 + 8263 - 9866) / 3)
        self.assertEqual(
            found.chars,
            dict.fromkeys(bd.SOURCES, 0) | {"project_read": len(self.CAT_OUTPUT)},
        )

    def test_usage_sum_check_matches_and_mismatches(self):
        self.assertIs(_found(bd.agy_breakdown(self.STREAM)).usage_sums_match, True)
        tampered = self.STREAM.replace('"input_tokens":16760', '"input_tokens":16761')
        self.assertIs(_found(bd.agy_breakdown(tampered)).usage_sums_match, False)


class ReportTests(unittest.TestCase):
    def _trial(self, arm: str, trial: int, transcript: str) -> harness.TrialOutcome:
        return harness.TrialOutcome(
            "cwd-drift",
            arm,
            trial,
            True,
            "ok",
            output_tokens=40,
            **harness._breakdown_fields("claude", transcript),
        )

    def test_means_per_arm(self):
        outcomes = [
            self._trial("raven", 1, _claude(510)),
            harness.TrialOutcome(
                "cwd-drift", "raven", 2, True, "ok", output_tokens=60, initial_context=300, turns=2
            ),
        ]
        self.assertEqual(harness._mean_field(outcomes, "cwd-drift", "raven", "turns"), 2.5)
        self.assertEqual(
            harness._mean_field(outcomes, "cwd-drift", "raven", "initial_context"), 200
        )
        self.assertEqual(harness._mean_field(outcomes, "cwd-drift", "raven", "output_tokens"), 50)
        self.assertIsNone(harness._mean_field(outcomes, "cwd-drift", "control", "turns"))

    def test_mismatch_is_reported_without_failing(self):
        outcomes = [
            self._trial("control", 1, _claude(510)),
            self._trial("raven", 2, _claude(1)),
        ]
        report = "\n".join(harness.render_breakdown(outcomes, ["cwd-drift"]))
        self.assertIn("| `cwd-drift` | control | 100 | 3.0 | 75 | 40 | 32 | 37 | 0 |", report)
        self.assertIn("differ from `result.usage` in `cwd-drift` raven trial 2", report)

    def test_codex_row_prints_na(self):
        item = {"type": "command_execution", "command": "ls", "aggregated_output": "a\n"}
        transcript = json.dumps({"type": "item.completed", "item": item}) + "\n"
        transcript += json.dumps({"type": "turn.completed", "usage": {"output_tokens": 3}})
        outcome = harness.TrialOutcome(
            "cwd-drift", "raven", 1, True, "ok", **harness._breakdown_fields("codex", transcript)
        )
        report = "\n".join(harness.render_breakdown([outcome], ["cwd-drift"]))
        self.assertIn(
            "| `cwd-drift` | raven | n/a | n/a | n/a | n/a | 0 | 0 | 0 | 0 | 0 | 2 |", report
        )

    def test_csv_appends_breakdown_columns_after_existing_ones(self):
        self.assertEqual(harness.CSV_COLUMNS[:13][-2:], ("raven_config", "jobs"))
        text = harness.render_trials_csv(
            [self._trial("raven", 1, _claude(510))], "claude", "s", None, 1
        )
        row = next(csv.DictReader(io.StringIO(text)))
        self.assertEqual(
            (row["initial_context"], row["turns"], row["chars_hook"], row["usage_sums_match"]),
            ("100", "3", "32", "true"),
        )


if __name__ == "__main__":
    unittest.main()
