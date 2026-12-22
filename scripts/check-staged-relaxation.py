#!/usr/bin/env python3
r"""Block a staged change that quietly relaxes a quality gate.

A relaxation may still land, but only as a line a reviewer can see someone
chose. Five detectors run over the staged index:

1. **An unexplained suppression comment** added to a `.py` file: no rule
   code, or a code with no reason. File-level blanket forms (`ruff: noqa` or
   `flake8: noqa` with no code, `mypy: ignore-errors`) always report. The committed and
   staged versions of the file are each reduced to a multiset of reportable
   suppressions; only a staged one with no committed counterpart is a
   finding. A suppression that moved, was reindented, or travelled through a
   rename stays silent; a second copy, or one that lost its reason, reports.
2. **A linter config edit that loosens the gate**, found by comparing the
   committed and staged files through `raven_lib.gate_config.relaxations`:
   widening ruff's `ignore`, adding a `per-file-ignores` entry, dropping a
   rule from `select`, lowering pyright's `typeCheckingMode`, setting mypy's
   `ignore_errors`. Tightening never reports. Only config files `gate_config`
   can read are compared. The `ruff.toml` Raven ships directly inside its own
   dot-directories is skipped: it covers installed copies, and a rule there
   never loosens a check on their sources under `common/`.
3. **A test removed or switched off.** An added unconditional skip
   (`@pytest.mark.skip`, `@unittest.skip`, `self.skipTest`) reports;
   `skipif`/`skipIf`/`skipUnless` never does, because it states when the test
   does not apply. A file ending the diff with fewer test functions than it
   started with reports the net loss; a rename or replacement stays silent.
   A data row under `tests/data/grader_cases/` (a line opening `{"name":`)
   counts as a test of `tests/test_eval_harness.py`, the file that runs
   them, so moving cases into data neither hides a removal nor reports one.
   A test file deleted outright stays silent when at least one `scripts/`
   module it imported, or named in a `scripts/...py` literal, at HEAD is
   deleted outright (not renamed) in the same change, even if its other
   imports stay.
4. **A gate limit moved the loose way.** `LIMIT_CONSTANTS` names Raven's own
   budgets and which direction loosens each. A removed entry counts as
   loosened, except a `self-check.py` `THRESHOLDS` budget whose file the same
   change deletes.
5. **A gate dropped from `check-fast` or `check-staged`** in the root justfile.

A line carrying the literal marker `raven-hygiene: allow` is exempt, as in
`check-staged-hygiene.py`. For a config file the marker is applied before
parsing. A test-count finding has no line to mark; a marker on any added line
in the same file suppresses it. For detector 3 the marker also reaches back
over a construct a closing bracket ends (`marker_covered_lines`).

Repo-owned, not shipped; wired in via the `justfile`'s `relaxation` recipe.
Exit codes: 0 (clean, including an empty staged diff), 1 (a finding was
reported -- blocks the commit), 2 (the staged diff could not be read due to
a tooling/environment problem, not a content finding).
"""

from __future__ import annotations

import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from gate_limits import LIMIT_CONSTANTS, limit_values  # noqa: E402 -- needs the sys.path insert above
from raven_lib.gate_config import (  # noqa: E402 -- needs the sys.path insert above
    is_known_config,
    read_config_text,
    relaxations,
)
from staged_diff import (  # noqa: E402 -- needs the sys.path insert above
    ALLOW_MARKER,
    covered_index_lines,
    has_marker,
    head_blob,
    index_blob,
    iter_added_lines,
    iter_changed_entries,
    iter_changed_paths,
    iter_removed_lines,
    staged_diff,
)

#: One finding: (path, line number in the new file, content, reason, hint).
#: `line_no == 0` means the finding is about the file as a whole -- a config
#: comparison or a test count -- and has no single line to point at, so its
#: `hint` says where the escape marker goes instead.
Finding = tuple[str, int, str, str, str]

#: What a suppression is, for the purpose of matching a staged one against a
#: committed one: which form it takes, the rule codes it names, and whether it
#: carries a reason. Nothing positional, so the same suppression on a
#: different line -- or in a renamed file -- is still the same suppression.
SuppressionRecord = tuple[str, tuple[str, ...], bool]

#: Where to put the marker for a finding that has no line of its own.
_CONFIG_HINT = (
    "Restore the setting, or mark the config line that changed with a trailing "
    f"`{ALLOW_MARKER}` comment."
)
_TEST_HINT = (
    "Restore the test or add its replacement, or mark any added line in this file with a "
    f"trailing `{ALLOW_MARKER}` comment."
)
_LINE_HINT = (
    "Fix the code instead, narrow the suppression to one rule code and say why, or "
    f"suppress a reviewed line with a trailing `{ALLOW_MARKER}` comment."
)

# A suppression comment's rule codes, then whatever follows them. Each
# pattern is written so this file does not match itself: the literal text
# below is a backslash-s, never a space, where a real suppression has one.
_CODE = r"[A-Za-z]+[0-9]+"
_NOQA_RE = re.compile(
    rf"#\s*noqa(?::\s*(?P<codes>{_CODE}(?:\s*,\s*{_CODE})*))?(?P<rest>.*)$",
    re.IGNORECASE,
)
_TYPE_IGNORE_RE = re.compile(r"#\s*type:\s*ignore(?:\[(?P<codes>[^\]]*)\])?(?P<rest>.*)$")
_PYRIGHT_IGNORE_RE = re.compile(r"#\s*pyright:\s*ignore(?:\[(?P<codes>[^\]]*)\])?(?P<rest>.*)$")

_SUPPRESSIONS = (
    (_NOQA_RE, "`noqa`"),
    (_TYPE_IGNORE_RE, "`type: ignore`"),
    (_PYRIGHT_IGNORE_RE, "`pyright: ignore`"),
)

#: File-level blankets. Neither has a narrow form, so both always report.
_FILE_BLANKETS = (
    (
        re.compile(r"#\s*(?:ruff|flake8)\s*:\s*noqa\s*$", re.IGNORECASE),
        "a file-level ruff/flake8 `noqa`",
    ),
    (re.compile(r"#\s*mypy\s*:\s*ignore-errors\b", re.IGNORECASE), "a file-level mypy ignore"),
)

#: Characters a reason may be introduced by; stripped before measuring it.
_REASON_LEAD = " \t-\u2013\u2014:#"

#: A reason shorter than this is not one. Three characters admits an issue
#: number and rejects a stray separator left behind.
_MIN_REASON_LENGTH = 3

_TEST_DEF_RE = re.compile(r"^\s*(?:async\s+)?def\s+(test_[A-Za-z0-9_]*)")

#: Directories of JSON case files, and the test file that runs each one. A
#: row is one line opening `{"name":`; it counts as a test of its runner.
_DATA_CASE_RUNNERS = (("tests/data/grader_cases/", "tests/test_eval_harness.py"),)
_DATA_CASE_RE = re.compile(r'^\s*\{\s*"name"\s*:')

#: Unconditional skips. `\b` after `skip` is what excludes `skipif`,
#: `skipIf`, and `skipUnless`: a conditional skip names the condition under
#: which the test does not apply, which is a scoped statement about the
#: environment, not a gate being switched off.
_SKIP_RES = (
    (re.compile(r"@\s*pytest\.mark\.skip\b"), "an unconditional `@pytest.mark.skip`"),
    (re.compile(r"@\s*pytest\.mark\.xfail\b"), "an `@pytest.mark.xfail`"),
    (re.compile(r"@\s*unittest\.skip\b"), "an unconditional `@unittest.skip`"),
    (re.compile(r"\bself\.skipTest\s*\("), "a `self.skipTest(...)` call"),
    (re.compile(r"(?<!\w)pytest\.skip\s*\("), "a `pytest.skip(...)` call"),
)


def _is_python(path: str) -> bool:
    return path.endswith(".py")


def _data_case_runner(path: str, content: str) -> str | None:
    """The test file a data row at ``path`` counts toward, else None."""
    if not path.endswith(".json") or not _DATA_CASE_RE.match(content):
        return None
    for directory, runner in _DATA_CASE_RUNNERS:
        if path.startswith(directory):
            return runner
    return None


def _is_test_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return _is_python(path) and (
        name.startswith("test_") or name.endswith("_test.py") or "/tests/" in f"/{path}"
    )


def _normalized_codes(raw: str | None) -> tuple[str, ...]:
    """The rule codes a suppression names, order- and case-insensitive."""
    if not raw:
        return ()
    return tuple(sorted(code.strip().lower() for code in raw.split(",") if code.strip()))


def _offending_suppression(content: str) -> tuple[SuppressionRecord, str] | None:
    """A line's suppression record and why it is a finding, or None when it is fine.

    Two triggers, both from `raven-python.md`'s "narrowest scoped suppression
    with a reason comment": no rule code means the line is silenced wholesale,
    and no reason means the next reader cannot tell a considered exception
    from a shortcut. A line carrying no suppression, or one narrow enough to
    pass, returns None and never enters the comparison -- it could not be
    reported either way, so tracking it would add state without changing an
    outcome.
    """
    for pattern, label in _FILE_BLANKETS:
        if pattern.search(content):
            return (label, (), False), f"{label}, which no rule code can narrow"

    for pattern, label in _SUPPRESSIONS:
        match = pattern.search(content)
        if match is None:
            continue
        raw_codes = (match.group("codes") or "").strip()
        codes = _normalized_codes(raw_codes)
        has_reason = len(match.group("rest").strip(_REASON_LEAD).strip()) >= _MIN_REASON_LENGTH
        if not raw_codes:
            return (label, codes, has_reason), f"a blanket {label} with no rule code"
        if not has_reason:
            return (label, codes, has_reason), f"a {label} with a rule code but no reason"
        return None
    return None


def _offending_suppressions(text: str):
    """Yield (line_no, content, record, reason) for each reportable line of `text`.

    A line carrying the escape marker is dropped, on the committed side as
    well as the staged one: deleting a marker from a still-reasonless
    suppression has to start reporting it again, which only happens if the
    committed side never counted it either.
    """
    for line_no, content in enumerate(text.splitlines(), start=1):
        if has_marker(content):
            continue
        found = _offending_suppression(content)
        if found is not None:
            record, reason = found
            yield line_no, content, record, reason


def _suppression_findings() -> list[Finding]:
    """Compare each staged `.py` file's suppressions against its committed self.

    The committed side becomes a multiset of records. Walking the staged file
    in line order, a suppression the multiset still holds is spent against it
    and stays silent; one it does not hold is reported at the line it sits on
    in the staged file. A file with no committed version -- a new file, or one
    `index_blob` finds and HEAD does not -- starts from an empty multiset, so
    every suppression it introduces reports.

    A staged file holding no reportable suppression cannot produce a finding
    whatever HEAD says, so its committed blob is never read: that keeps the
    added `git show` to the few files in a commit that carry one.
    """
    findings: list[Finding] = []
    for path, source_path in sorted(_changed_python_paths()):
        after_text = index_blob(path)
        if after_text is None:
            continue
        staged = list(_offending_suppressions(after_text))
        if not staged:
            continue
        committed: Counter[SuppressionRecord] = Counter(
            record
            for _line_no, _content, record, _reason in _offending_suppressions(
                head_blob(source_path) or ""
            )
        )
        for line_no, content, record, reason in staged:
            if committed[record] > 0:
                committed[record] -= 1
                continue
            findings.append((path, line_no, content, reason, _LINE_HINT))
    return findings


def _changed_python_paths():
    """Yield (staged path, committed path) for each changed `.py` file.

    The two differ only for a staged rename or copy, where the committed
    content is at the old path. Without that, `git mv` plus any edit would
    report every suppression the file already carried.
    """
    for status, old_path, path in iter_changed_entries():
        if status[0] == "D" or not _is_python(path):
            continue
        yield path, old_path


#: The shipped nested ruff configs and this repository's installed copies of them.
_INSTALLED_COPY_CONFIG_RE = re.compile(r"(?:python/)?\.(?:agents|claude|codex|raven)/ruff\.toml")


def _config_findings() -> list[Finding]:
    """Compare each staged config file against its committed self."""
    findings: list[Finding] = []
    for path in sorted(iter_changed_paths()):
        if not is_known_config(path) or _INSTALLED_COPY_CONFIG_RE.fullmatch(path):
            continue
        after_text = index_blob(path)
        if after_text is None:
            continue
        before_text = head_blob(path) or ""
        before = read_config_text(_without_marked_lines(before_text), path)
        after = read_config_text(_without_marked_lines(after_text), path)
        for _key, description in relaxations(before, after):
            findings.append(
                (path, 0, description, "staged edit loosens a quality gate", _CONFIG_HINT)
            )
    return findings


#: The recipes whose gates must keep running: `check` reaches `check-fast`, and the
#: pre-commit hook runs `check-staged`.
_GATE_RECIPES = ("check-fast", "check-staged")

_LIMIT_HINT = (
    "Keep the limit and fix what exceeds it, or mark the changed line with a trailing "
    f"`{ALLOW_MARKER}` comment that says why the limit moves."
)


def _is_deleted_file_budget(path: str, name: str, key: str) -> bool:
    """A `THRESHOLDS` budget whose file the staged change deletes cannot be loosened."""
    return (
        path == "scripts/self-check.py"
        and name == "THRESHOLDS"
        and bool(key)
        and head_blob(key) is not None
        and index_blob(key) is None
    )


def _limit_findings() -> list[Finding]:
    """Report a named gate limit that moved in its loosening direction, or vanished."""
    findings: list[Finding] = []
    changed = set(iter_changed_paths())
    for path, names in sorted(LIMIT_CONSTANTS.items()):
        if path not in changed:
            continue
        after_text = index_blob(path) or ""
        after_lines = after_text.splitlines()
        before = limit_values(head_blob(path) or "", names)
        after = limit_values(after_text, names)
        for (name, key), (old, _line) in sorted(before.items()):
            label = f"{name}[{key!r}]" if key else name
            if (name, key) not in after:
                if not _is_deleted_file_budget(path, name, key):
                    findings.append(
                        (path, 0, label, "staged edit removes a gate limit", _LIMIT_HINT)
                    )
                continue
            new, line = after[(name, key)]
            loosened = new > old if names[name] == "up" else new < old
            if loosened and not has_marker(after_lines[line - 1]):
                findings.append(
                    (
                        path,
                        line,
                        after_lines[line - 1].strip(),
                        f"a looser gate limit: {label} from {old} to {new}",
                        _LIMIT_HINT,
                    )
                )
    return findings


def _recipe_deps(text: str, recipe: str) -> tuple[set[str], str]:
    match = re.search(rf"^{recipe}\s*:(?P<deps>[^#\n]*)", text, re.MULTILINE)
    if match is None:
        return set(), ""
    line = text.splitlines()[text.count("\n", 0, match.start())]
    return set(match.group("deps").split()), line


def _gate_recipe_findings() -> list[Finding]:
    """Report a gate dropped from one of the root justfile's `_GATE_RECIPES`."""
    if "justfile" not in set(iter_changed_paths()):
        return []
    before_text = head_blob("justfile") or ""
    after_text = index_blob("justfile") or ""
    findings: list[Finding] = []
    for recipe in _GATE_RECIPES:
        before, _ = _recipe_deps(before_text, recipe)
        after, line = _recipe_deps(after_text, recipe)
        dropped = sorted(before - after)
        if dropped and not has_marker(line):
            findings.append(
                (
                    "justfile",
                    0,
                    f"{recipe}: dropped {', '.join(dropped)}",
                    "staged edit removes a gate from the root justfile",
                    _LIMIT_HINT,
                )
            )
    return findings


def _without_marked_lines(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not has_marker(line))


_FROM_IMPORT_RE = re.compile(r"^\s*from\s+([\w.]+)\s+import\s+(\([^)]*\)|[^\n#]*)", re.MULTILINE)
_IMPORT_RE = re.compile(r"^\s*import\s+([\w.]+)", re.MULTILINE)
_PY_LITERAL_RE = re.compile(r"""["'](scripts/[\w./-]+\.py)["']""")


def _script_subjects(text: str) -> set[str]:
    """The `scripts/` files a test file imports or names by a `scripts/...py` literal."""
    names = {m.group(1) for m in _IMPORT_RE.finditer(text)}
    for m in _FROM_IMPORT_RE.finditer(text):
        names.add(m.group(1))
        imported = m.group(2).strip("() \n").split(",")
        names.update(f"{m.group(1)}.{n.split()[0]}" for n in imported if n.strip())
    candidates = set()
    for name in names:
        base = "scripts/" + name.replace(".", "/")
        candidates.update((f"{base}.py", f"{base}/__init__.py"))
    candidates.update(_PY_LITERAL_RE.findall(text))
    return {path for path in candidates if head_blob(path) is not None}


def _plain_deletions() -> frozenset[str]:
    """Paths the staged change deletes outright; a rename (`R`) is not a deletion.

    Empty when git cannot answer, which leaves every test-count finding standing.
    """
    result = subprocess.run(
        ["git", "diff", "--cached", "-M", "--no-color", "--name-status", "-z"],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        return frozenset()
    fields = result.stdout.decode("utf-8", errors="replace").split("\0")
    deleted: set[str] = set()
    i = 0
    while i + 1 < len(fields) and fields[i]:
        if fields[i] == "D":
            deleted.add(fields[i + 1])
        # A rename or copy record carries two paths; every other status one.
        i += 3 if fields[i][0] in "RC" else 2
    return frozenset(deleted)


def _retired_with_its_subject(path: str, deleted: frozenset[str]) -> bool:
    """A test file the change deletes, along with a `scripts/` module it exercised."""
    if path not in deleted:
        return False
    text = head_blob(path)
    return text is not None and any(subject in deleted for subject in _script_subjects(text))


def _test_findings(diff_text: str) -> list[Finding]:
    """Report an added unconditional skip, and a file that net-loses test functions.

    A marker's reach comes from `marker_covered_lines`, not from the added
    line alone: `ruff format` splits a long `@pytest.mark.skip(reason=...)`
    and leaves the marker on the closing bracket, two lines below the
    decorator reported here. `marked_files`, which suppresses the
    file-level test-count finding, is still filled only where a marker was
    actually written -- that escape hatch has no bracket to reach back from.
    """
    findings: list[Finding] = []
    added_tests: dict[str, int] = {}
    removed_tests: dict[str, list[str]] = {}
    marked_files: set[str] = set()
    covered_cache: dict[str, frozenset[int]] = {}

    for path, line_no, content in iter_added_lines(diff_text):
        if line_no is None:
            continue
        runner = _data_case_runner(path, content)
        if runner:
            added_tests[runner] = added_tests.get(runner, 0) + 1
            continue
        if not _is_test_file(path):
            continue
        if has_marker(content):
            marked_files.add(path)
            continue
        if line_no in covered_index_lines(path, covered_cache):
            continue
        definition = _TEST_DEF_RE.match(content)
        if definition:
            added_tests[path] = added_tests.get(path, 0) + 1
        for pattern, label in _SKIP_RES:
            if pattern.search(content):
                findings.append((path, line_no, content, f"{label} on a test", _LINE_HINT))
                break

    for path, content in iter_removed_lines(diff_text):
        runner = _data_case_runner(path, content)
        if runner:
            row = re.match(r'\s*\{\s*"name"\s*:\s*"([^"]*)"', content)
            removed_tests.setdefault(runner, []).append(row.group(1) if row else "case")
            continue
        if not _is_test_file(path):
            continue
        definition = _TEST_DEF_RE.match(content)
        if definition:
            removed_tests.setdefault(path, []).append(definition.group(1))

    deleted = _plain_deletions() if removed_tests else frozenset()
    for path in sorted(removed_tests):
        if path in marked_files or _retired_with_its_subject(path, deleted):
            continue
        lost = len(removed_tests[path]) - added_tests.get(path, 0)
        if lost <= 0:
            continue
        names = ", ".join(f"`{name}`" for name in sorted(removed_tests[path]))
        findings.append(
            (
                path,
                0,
                f"{lost} more test function(s) removed than added ({names})",
                "staged edit deletes a test with no replacement",
                _TEST_HINT,
            )
        )
    return findings


def find_findings(diff_text: str) -> list[Finding]:
    """Every relaxation the staged diff introduces, across all five detectors."""
    findings: list[Finding] = _suppression_findings()
    findings.extend(_config_findings())
    findings.extend(_test_findings(diff_text))
    findings.extend(_limit_findings())
    findings.extend(_gate_recipe_findings())
    return findings


def _report(findings: list[Finding]) -> None:
    """Print one diagnostic block per finding to stderr."""
    for path, line_no, content, reason, hint in findings:
        if line_no == 0:
            print(f"{path}: {reason}", file=sys.stderr)
            print(f"    {content}", file=sys.stderr)
        else:
            print(f"{path}:{line_no}: staged line adds {reason}", file=sys.stderr)
            print(f"    + {content}", file=sys.stderr)
        print(f"  {hint}", file=sys.stderr)


def main() -> int:
    """Scan the staged diff, report findings on stderr, and return an exit code."""
    try:
        diff_text = staged_diff()
    except (subprocess.CalledProcessError, OSError) as exc:
        print(f"error: raven-relaxation: could not read the staged diff: {exc}", file=sys.stderr)
        return 2
    findings = find_findings(diff_text)
    if findings:
        _report(findings)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
