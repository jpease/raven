#!/usr/bin/env python3
"""Raven's own self-test: install-shape/budget validations, a real self-upgrade, then the test suite.

This is the workflow `CLAUDE.md`'s "Self-Test Workflow" section tells agents to
run after touching templates or `raven.py`: it dogfoods `raven upgrade` against
this very repository, so a regression here is a regression any downstream
consumer would hit too.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RAVEN_SCRIPT = REPO_ROOT / "scripts" / "raven.py"


def run(
    label: str, args: list[str], extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run a subprocess step, printing its output (and exiting) only on failure."""
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", **(extra_env or {})}
    result = subprocess.run(
        args,
        cwd=REPO_ROOT,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    if result.returncode != 0:
        # Surface full output only on failure, so a real error is not buried
        # under routine success chatter from upgrades, linters, and tests.
        print(f"==> {label}")
        print(result.stdout, end="")
        raise SystemExit(result.returncode)
    print(f"==> {label} ok")
    return result


def load_raven_module():
    """Import `raven_lib`, adding its parent directory to ``sys.path`` first if needed."""
    scripts_dir = str(RAVEN_SCRIPT.parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import raven_lib

    return raven_lib


def validate_shared_docs_sync() -> None:
    """Fail if a language template's copy of a shared ``.claude/docs`` file has drifted from common/."""
    print("==> validate shared docs are in sync with common/")
    non_template_dirs = load_raven_module().NON_TEMPLATE_DIRS
    common_docs = REPO_ROOT / "common" / ".claude" / "docs"
    language_dirs = [
        d
        for d in REPO_ROOT.iterdir()
        if d.is_dir() and not d.name.startswith(".") and d.name not in non_template_dirs
    ]
    mismatches: list[str] = []
    for lang_dir in sorted(language_dirs):
        lang_docs = lang_dir / ".claude" / "docs"
        if not lang_docs.is_dir():
            continue
        for doc in lang_docs.iterdir():
            common_copy = common_docs / doc.name
            if not common_copy.exists():
                continue
            if doc.read_bytes() != common_copy.read_bytes():
                mismatches.append(
                    f"{doc.relative_to(REPO_ROOT)} differs from common/.claude/docs/{doc.name}"
                )
    if mismatches:
        for m in mismatches:
            print(f"  MISMATCH: {m}")
        raise SystemExit("Shared docs are out of sync with common/. Update both copies.")
    print("shared docs sync ok")


# Shared paths every language tree symlinks back to common/ rather than
# copying (see .claude/docs/raven-namespace.md). Update this list by hand when
# a new shared path is added to the trees -- mirrors the THRESHOLDS/PROFILES
# dicts below, which take the same "add it here" maintenance.
_TREE_SYMLINKS_TO_COMMON = [
    ".agents/skills",
    ".claude/agents/raven-code-reviewer.md",
    ".claude/agents/raven-codebase-cartographer.md",
    ".claude/agents/raven-prose-reviewer.md",
    ".claude/agents/raven-refactor-reviewer.md",
    ".claude/agents/raven-security-reviewer.md",
    ".claude/agents/raven-test-debugger.md",
    ".claude/docs/raven-agent-asymmetries.md",
    ".claude/docs/raven-agent-compatibility.md",
    ".claude/docs/raven-antipatterns.md",
    ".claude/docs/raven-authority-map.md",
    ".claude/docs/raven-ci-failures.md",
    ".claude/docs/raven-coding-principles.md",
    ".claude/docs/raven-delegation.md",
    ".claude/docs/raven-guardrails.md",
    ".claude/docs/raven-lsp-mcp.md",
    ".claude/docs/raven-namespace.md",
    ".claude/docs/raven-precedents.md",
    ".claude/docs/raven-sandbox.md",
    ".claude/docs/raven-semgrep.md",
    ".claude/docs/raven-tool-assessment.md",
    ".claude/hooks",
    ".claude/rules/raven-comments.md",
    ".claude/rules/raven-prose.md",
    ".claude/scripts",
    ".claude/settings.json",
    ".codex/agents",
    ".codex/hooks",
    ".codex/hooks.json",
    ".codex/rules",
    ".codex/scripts",
    ".raven/git-hooks",
    "AGENTS.md",
]
# Shared paths that symlink within their own tree rather than into common/.
# CLAUDE.md is deliberately absent here (#253): it is a plain one-line file
# ("@AGENTS.md") in every tree, not a symlink -- see validate_claude_import().
_TREE_SYMLINKS_WITHIN_TREE = {
    ".claude/skills": "../.agents/skills",
}


def _language_dirs() -> list[Path]:
    non_template_dirs = load_raven_module().NON_TEMPLATE_DIRS
    return sorted(
        d
        for d in REPO_ROOT.iterdir()
        if d.is_dir() and not d.name.startswith(".") and d.name not in non_template_dirs
    )


def validate_symlink_canonicality() -> None:
    """Each language tree symlinks its shared paths to common/ (or, for
    .claude/skills, to the in-tree canonical file) instead of carrying its own
    copy. A stray `cp` during a manual edit or guided merge can silently
    replace a symlink with a real file, which then drifts from common/
    unnoticed -- catch that here instead of relying on `ls -l`.
    """
    print("==> validate language-tree symlink canonicality")
    problems: list[str] = []
    for lang_dir in _language_dirs():
        for rel in _TREE_SYMLINKS_TO_COMMON:
            expected = REPO_ROOT / "common" / rel
            problems.extend(_check_tree_symlink(lang_dir / rel, expected))
        for rel, relative_target in _TREE_SYMLINKS_WITHIN_TREE.items():
            target = lang_dir / rel
            expected = (target.parent / relative_target).resolve()
            problems.extend(_check_tree_symlink(target, expected))

    if problems:
        for p in problems:
            print(f"  {p}")
        raise SystemExit(
            "Language-tree symlink canonicality broken. Restore the symlink "
            "instead of copying content -- see .claude/docs/raven-namespace.md."
        )
    print("symlink canonicality ok")


def _check_tree_symlink(target: Path, expected: Path) -> list[str]:
    label = str(target.relative_to(REPO_ROOT))
    if not target.exists() and not target.is_symlink():
        return [f"MISSING: {label}"]
    if not target.is_symlink():
        return [f"NOT A SYMLINK: {label} (real file/dir where a symlink is expected)"]
    if target.resolve() != expected.resolve():
        return [
            f"MISDIRECTED: {label} -> {os.readlink(target)} (expected to resolve to {expected})"
        ]
    return []


def validate_claude_import() -> None:
    """Each language tree's CLAUDE.md is a plain file containing `@AGENTS.md`, not a symlink (#253).

    A symlinked CLAUDE.md breaks on a Windows checkout without symlink
    support (git materializes it as a regular file holding the literal target
    text), so every tree carries its own plain one-line import file instead --
    deliberately not a symlink to a shared copy either, since that would
    reintroduce the same failure mode one hop removed.
    """
    print("==> validate CLAUDE.md import files")
    problems: list[str] = []
    for lang_dir in _language_dirs():
        claude = lang_dir / "CLAUDE.md"
        label = str(claude.relative_to(REPO_ROOT))
        if not claude.exists() and not claude.is_symlink():
            problems.append(f"MISSING: {label}")
            continue
        if claude.is_symlink():
            problems.append(f"IS A SYMLINK: {label} (expected a plain @AGENTS.md import file)")
            continue
        if claude.read_text(encoding="utf-8").strip() != "@AGENTS.md":
            problems.append(f"WRONG CONTENT: {label} (expected exactly '@AGENTS.md')")
    if problems:
        for p in problems:
            print(f"  {p}")
        raise SystemExit("CLAUDE.md import files broken. See #253.")
    print("CLAUDE.md import files ok")


def _template_rules_files() -> dict[str, Path]:
    """Map template dir name -> its raven-<name>.md rules file, if any."""
    non_template_dirs = load_raven_module().NON_TEMPLATE_DIRS
    found: dict[str, Path] = {}
    for d in sorted(REPO_ROOT.iterdir()):
        if not d.is_dir() or d.name.startswith(".") or d.name in non_template_dirs:
            continue
        rules_file = d / ".claude" / "rules" / f"raven-{d.name}.md"
        if rules_file.exists():
            found[d.name] = rules_file
    return found


_FRONTMATTER_RE = re.compile(r"\A---\n(.*?)^---\n", re.DOTALL | re.MULTILINE)
# The documented `paths:` subset: a YAML list of one double-quoted glob per line.
_PATHS_FRONTMATTER_RE = re.compile(r'\Apaths:\n(?:  - "[^"\n]+"\n)+\Z')
# An `@path` import token; Claude Code loads imports at launch even from a
# path-scoped rule, so a rules file may not carry one.
_IMPORT_RE = re.compile(r"(?<![\w`])@[\w./~-]*[\w/]")
_CODE_FENCE_RE = re.compile(r"^```.*?^```", re.DOTALL | re.MULTILINE)
_CODE_SPAN_RE = re.compile(r"`[^`\n]*`")


def _strip_frontmatter(text: str) -> str:
    """Drop a leading `---` ... `---` block; Claude Code strips it before loading."""
    return _FRONTMATTER_RE.sub("", text, count=1)


def validate_rule_scoping() -> None:
    """Fail unless language rules are path-scoped and the rest stay unscoped.

    Claude Code loads a rule whose frontmatter fails to parse unconditionally
    and silently, so only the documented `paths:` subset is accepted.
    """
    print("==> validate rules file path scoping")
    problems: list[str] = []
    rules = _template_rules_files()
    unscoped = [REPO_ROOT / "dotfiles" / ".claude" / "rules" / "raven-dotfiles.md"]
    unscoped += sorted((REPO_ROOT / "common" / ".claude" / "rules").glob("*.md"))
    for name, path in rules.items():
        if name == "dotfiles":
            continue
        match = _FRONTMATTER_RE.match(path.read_text(encoding="utf-8"))
        if match is None or not _PATHS_FRONTMATTER_RE.match(match.group(1)):
            problems.append(f"{path.relative_to(REPO_ROOT)}: needs a `paths:` list of quoted globs")
    problems.extend(
        f"{path.relative_to(REPO_ROOT)}: always-loaded rule carries frontmatter"
        for path in unscoped
        if path.exists() and _FRONTMATTER_RE.match(path.read_text(encoding="utf-8"))
    )
    for path in [*rules.values(), *unscoped]:
        if not path.exists():
            continue
        prose = _CODE_SPAN_RE.sub("", _CODE_FENCE_RE.sub("", path.read_text(encoding="utf-8")))
        if _IMPORT_RE.search(prose):
            problems.append(f"{path.relative_to(REPO_ROOT)}: `@path` import in a rules file")
    if problems:
        for p in problems:
            print(f"  {p}")
        raise SystemExit("Rules file scoping broken.")
    print("rules scoping ok")


def validate_context_budget() -> None:
    """Fail if any instruction file exceeds its per-file word budget.

    Every rules file must have a threshold entry -- a new one with no entry
    fails loudly rather than silently going unbudgeted. Frontmatter is not
    counted: Claude Code strips it before loading.
    """
    # AGENTS.md and shared rules always load; a language rule loads on a read or
    # edit matching its `paths`. Raise a threshold only for an observed failure
    # (a correction someone had to make, a guardrail an agent worked around) and
    # name it beside the raise; anticipated failures fill context with unmeasured
    # guidance. Same standard as `.claude/docs/raven-namespace.md`.
    #
    # Removals carry the same bar, which this gate cannot enforce: deleting
    # guidance is the cheapest pass. Say what removed guidance was for and why it
    # stopped earning its place. Lower the threshold in the same commit when a
    # trim opens real headroom.
    THRESHOLDS: dict[str, int] = {
        # Raised for observed failures: guardrail-block handling (an agent asked
        # approval a deny cannot grant, then used an allowed equivalent), the
        # Convergence section (no approved exit when patches stop converging),
        # and corrected `rg`/ast-grep empty-result guidance. Each is needed at
        # the moment of the decision, so it lives in always-loaded context.
        # Tightened after the section ablation in docs/evaluation/agents-md-section-cost.md:
        # Primary Objective and Skills showed no measured effect and were cut.
        "common/AGENTS.md": 1275,
        # language-specific rules files
        "python/.claude/rules/raven-python.md": 760,
        "elixir/.claude/rules/raven-elixir.md": 890,
        "rust/.claude/rules/raven-rust.md": 820,
        "swift/.claude/rules/raven-swift.md": 640,
        "typescript/.claude/rules/raven-typescript.md": 660,
        "go/.claude/rules/raven-go.md": 840,
        "lua/.claude/rules/raven-lua.md": 680,
        "ruby/.claude/rules/raven-ruby.md": 850,
        "dotfiles/.claude/rules/raven-dotfiles.md": 530,
        # shared rules files (symlinked from language dirs)
        # Raised 75 -> 80 deliberately: this file is the only prose guardrail
        # that reaches ordinary chat, and the maintainer has named three tics
        # (adjudicate, vacuous, re-litigate) that only a loaded rule can catch.
        "common/.claude/rules/raven-comments.md": 75,
        "common/.claude/rules/raven-prose.md": 80,
    }
    print("==> validate context budget for instruction files")

    unbudgeted = [
        str(path.relative_to(REPO_ROOT))
        for path in _template_rules_files().values()
        if str(path.relative_to(REPO_ROOT)) not in THRESHOLDS
    ]
    if unbudgeted:
        raise SystemExit(
            "Rules file(s) with no context budget threshold: "
            f"{', '.join(sorted(unbudgeted))}. Add them to THRESHOLDS in "
            "validate_context_budget()."
        )

    offenders: list[str] = []
    for rel, limit in THRESHOLDS.items():
        path = REPO_ROOT / rel
        if not path.exists():
            print(f"  WARNING: {rel} not found, skipping budget check")
            continue
        count = len(_strip_frontmatter(path.read_text(encoding="utf-8")).split())
        if count > limit:
            offenders.append(f"  {rel}: {count} words (limit {limit})")
    if offenders:
        for line in offenders:
            print(line)
        raise SystemExit(
            "Context budget exceeded. Trim instruction files or raise thresholds with justification."
        )
    print("context budget ok")


def prose_style_targets() -> list[Path]:
    """Shipped prose the Raven Vale style is applied to.

    These are files that *use* the prose rules. The rules file, words.md, and
    both prose SKILL.md files are excluded: naming the banned words is their
    job, so a word-level check always trips on them. Their self-application is
    the long-word sweep, which no linter can run.

    Kept as a function rather than a constant so tests can assert coverage
    without duplicating the list.
    """
    return [
        REPO_ROOT / "common" / "AGENTS.md",
        REPO_ROOT / "README.md",
        REPO_ROOT / "CONTRIBUTING.md",
        *sorted((REPO_ROOT / "common" / ".claude" / "docs").glob("*.md")),
    ]


def validate_prose_style() -> None:
    """Fail if shipped prose violates the prose style Raven itself ships.

    Vale is optional. A missing binary prints a notice and returns, because
    templates must stay installable without a Go toolchain.
    """
    print("==> validate shipped prose against the Raven Vale style")

    if shutil.which("vale") is None:
        print("  vale not installed, skipping prose style check")
        return

    config = (
        REPO_ROOT
        / "common"
        / ".agents"
        / "skills"
        / "raven-write-prose"
        / "reference"
        / "vale"
        / ".vale.ini"
    )
    if not config.exists():
        print(f"  WARNING: {config.relative_to(REPO_ROOT)} not found, skipping")
        return

    targets = prose_style_targets()
    missing = [str(p.relative_to(REPO_ROOT)) for p in targets if not p.exists()]
    if missing:
        raise SystemExit(f"Prose style targets missing: {', '.join(sorted(missing))}.")

    # warning, not error: PlainWords is a hard ban and fails the gate, while
    # KeepTest is a suggestion that prompts a judgment call. Running at error
    # would gate on nothing, since no rule in the style is error level.
    result = subprocess.run(
        [
            "vale",
            f"--config={config}",
            "--output=line",
            "--minAlertLevel=warning",
            *[str(p) for p in targets],
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        print(result.stdout)
        raise SystemExit(
            "Shipped prose violates the Raven Vale style. A prose skill that "
            "fails its own rules has no standing -- fix the prose, not the style."
        )
    print("prose style ok")


def validate_aggregate_budget() -> None:
    """Fail if a language's SUM of instruction files exceeds its aggregate word budget.

    Complements `validate_context_budget`'s per-file caps: a file could stay
    under its own limit while every file's headroom is spent at once, bloating
    the total context a session loads. This closes that gap. Frontmatter is
    not counted: Claude Code strips it before loading.
    """
    # Per-language profile = the instruction load once the language rule has
    # triggered: AGENTS.md and the shared always-loaded rules, plus that
    # language's path-scoped rules file.
    # Per-file thresholds cap each file alone; this caps the SUM, which they do
    # not. Without it, every file could spend its individual headroom at once and
    # silently bloat the context window. Keep each budget below the sum of the
    # corresponding per-file thresholds so it stays a real, tighter constraint.
    SHARED = [
        "common/AGENTS.md",
        "common/.claude/rules/raven-comments.md",
        "common/.claude/rules/raven-prose.md",
    ]
    PROFILES: dict[str, tuple[int, str]] = {
        # language: (aggregate word budget, language rules file)
        # Each figure is the measured total plus ten words of headroom, or one
        # under the sum of its per-file thresholds where that is lower (python,
        # swift), so this is always the tighter cap. A raise to shared
        # `common/AGENTS.md` or a SHARED rules file is one event applied to
        # every profile. Raises so far: observable checks in `raven-python.md`,
        # AGENTS.md's Convergence section and search bullets, `raven-comments.md`
        # joining SHARED, and elixir's reset to total plus ten.
        "python": (2189, "python/.claude/rules/raven-python.md"),
        "elixir": (2288, "elixir/.claude/rules/raven-elixir.md"),
        "rust": (2178, "rust/.claude/rules/raven-rust.md"),
        "swift": (2069, "swift/.claude/rules/raven-swift.md"),
        "typescript": (2081, "typescript/.claude/rules/raven-typescript.md"),
        "go": (2199, "go/.claude/rules/raven-go.md"),
        "lua": (2072, "lua/.claude/rules/raven-lua.md"),
        "ruby": (2198, "ruby/.claude/rules/raven-ruby.md"),
        "dotfiles": (1923, "dotfiles/.claude/rules/raven-dotfiles.md"),
    }
    print("==> validate aggregate context budget per language profile")

    unprofiled = [name for name in _template_rules_files() if name not in PROFILES]
    if unprofiled:
        raise SystemExit(
            "Template(s) with a rules file but no aggregate context budget "
            f"profile: {', '.join(sorted(unprofiled))}. Add them to PROFILES in "
            "validate_aggregate_budget()."
        )

    offenders: list[str] = []
    for lang, (limit, rules_rel) in PROFILES.items():
        total = 0
        missing = False
        for rel in [*SHARED, rules_rel]:
            path = REPO_ROOT / rel
            if not path.exists():
                print(f"  WARNING: {rel} not found, skipping {lang} aggregate check")
                missing = True
                break
            total += len(_strip_frontmatter(path.read_text(encoding="utf-8")).split())
        if missing:
            continue
        if total > limit:
            offenders.append(f"  {lang}: {total} words (limit {limit})")
    if offenders:
        for line in offenders:
            print(line)
        raise SystemExit(
            "Aggregate context budget exceeded. Trim instruction files "
            "or raise the profile budget with justification."
        )
    print("aggregate context budget ok")


def _parse_frontmatter_description(text: str) -> str | None:
    """Return the `description:` value from a SKILL.md's leading `---` block.

    Stdlib-only: a simple line-prefix parse over the frontmatter
    (the block between the first two `---` lines), not a YAML dependency. Raven
    skill descriptions are single-line, which this assumes.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if line.startswith("description:"):
            return line[len("description:") :].strip()
    return None


# Each skill's `description:` is injected into every session's skill index, an
# always-loaded surface the rules budgets never see. Cap the SUM so the index
# cannot bloat unnoticed, and each description so one skill cannot eat the pool.
# Skills are canonical in common/.agents/skills, so counting common/ once
# matches what a session loads.
#
# Keep about 4 words of slack so unplanned growth trips this. Raise only
# alongside a new skill, to the new in-tree total plus that slack.
# Module-level so tests read the real numbers instead of restating them.
SKILL_DESCRIPTION_AGGREGATE_LIMIT = 435
SKILL_DESCRIPTION_PER_SKILL_LIMIT = 30


def validate_skill_description_budget() -> None:
    """Fail if any skill description exceeds its per-skill cap, or the total exceeds the aggregate cap.

    Every SKILL.md's frontmatter description contributes to the always-loaded
    skill index every session sees; an unbounded per-skill or aggregate total
    would silently bloat that index one skill at a time.
    """
    print("==> validate context budget for skill-index descriptions")

    skills_dir = REPO_ROOT / "common" / ".agents" / "skills"
    skill_files = sorted(skills_dir.glob("*/SKILL.md"))
    if not skill_files:
        raise SystemExit(
            f"No SKILL.md files under {skills_dir.relative_to(REPO_ROOT)}; "
            "skill-description budget cannot be validated."
        )

    total = 0
    unparseable: list[str] = []
    over_cap: list[str] = []
    for path in skill_files:
        description = _parse_frontmatter_description(path.read_text(encoding="utf-8"))
        if description is None:
            unparseable.append(str(path.relative_to(REPO_ROOT)))
            continue
        count = len(description.split())
        total += count
        if count > SKILL_DESCRIPTION_PER_SKILL_LIMIT:
            over_cap.append(
                f"  {path.parent.name}: {count} words (per-skill limit {SKILL_DESCRIPTION_PER_SKILL_LIMIT})"
            )

    if unparseable:
        raise SystemExit(
            "SKILL.md file(s) with no parseable description frontmatter: "
            f"{', '.join(sorted(unparseable))}."
        )
    if over_cap:
        for line in over_cap:
            print(line)
        raise SystemExit(
            f"Skill description exceeds the per-skill cap. Trim it to {SKILL_DESCRIPTION_PER_SKILL_LIMIT} "
            "words or fewer so one skill cannot dominate the skill-index budget."
        )
    if total > SKILL_DESCRIPTION_AGGREGATE_LIMIT:
        raise SystemExit(
            f"Skill-index description budget exceeded: {total} words "
            f"(limit {SKILL_DESCRIPTION_AGGREGATE_LIMIT}). Trim skill descriptions or raise the "
            "threshold with justification."
        )
    print(f"skill description budget ok ({total} words)")


def validate_installed_shape() -> None:
    """Fail unless this repo's own installed AGENTS.md/CLAUDE.md/.claude/skills shape is intact.

    Run both before and after the self-upgrade in `main`: before, to catch a
    pre-existing broken state early; after, to confirm the upgrade itself
    didn't damage the managed block or CLAUDE.md's import content.
    """
    print("==> validate installed RAVEN shape")
    raven = load_raven_module()
    agents = REPO_ROOT / "AGENTS.md"
    claude = REPO_ROOT / "CLAUDE.md"
    claude_skills = REPO_ROOT / ".claude" / "skills"

    if not agents.is_file():
        raise SystemExit("AGENTS.md is missing")
    block = raven.find_raven_block(agents.read_text(encoding="utf-8"))
    if block is None:
        raise SystemExit("AGENTS.md is missing a RAVEN-managed block")
    if not raven.raven_block_is_unchanged(block):
        raise SystemExit("AGENTS.md RAVEN-managed block was edited directly")
    if claude.is_symlink():
        raise SystemExit("CLAUDE.md must be a plain file (not a symlink), see #253")
    if not claude.is_file() or claude.read_text(encoding="utf-8").strip() != "@AGENTS.md":
        raise SystemExit("CLAUDE.md must be a plain file containing exactly '@AGENTS.md'")
    # #274: an installed .claude/skills is a per-file copy of .agents/skills,
    # never a symlink -- a symlink does not survive a checkout without symlink
    # support, and every skill under it must be a real file for the same
    # reason.
    if claude_skills.is_symlink():
        raise SystemExit(".claude/skills must be a real directory, not a symlink, see #274")
    if not claude_skills.is_dir():
        raise SystemExit(".claude/skills must be a directory of installed skill files")
    agents_skills = REPO_ROOT / ".agents" / "skills"
    missing = sorted(
        skill.name
        for skill in agents_skills.iterdir()
        # An empty directory is not a skill and carries nothing to mirror;
        # git does not track one either.
        if skill.is_dir()
        and any(child.is_file() for child in skill.rglob("*"))
        and not (claude_skills / skill.name).is_dir()
    )
    if missing:
        raise SystemExit(f".claude/skills is missing installed skill(s): {', '.join(missing)}")
    print("installed shape ok")


_LAST_VERIFIED_RE = re.compile(r"Last verified:\s*(\d{4}-\d{2}-\d{2})")
_FRESHNESS_MAX_DAYS = 180
_FRESHNESS_REQUIRED = {
    "raven-lsp-mcp.md",
    "raven-semgrep.md",
    "raven-tool-assessment.md",
}


def warn_stale_docs() -> None:
    """Warn if third-party setup docs are missing or stale freshness markers.

    Fatal when RAVEN_SELF_CHECK_STRICT_FRESHNESS=1 (set by the scheduled CI
    run), so the weekly cron actually fails instead of logging a warning
    inside an otherwise-green run nobody watches.
    """
    docs_dir = REPO_ROOT / "common" / ".claude" / "docs"
    today = datetime.date.today()
    warnings: list[str] = []

    for doc in sorted(docs_dir.glob("*.md")):
        text = doc.read_text(encoding="utf-8")
        m = _LAST_VERIFIED_RE.search(text)
        if m:
            try:
                verified = datetime.date.fromisoformat(m.group(1))
                age = (today - verified).days
                if age > _FRESHNESS_MAX_DAYS:
                    warnings.append(
                        f"  STALE: {doc.name} — last verified {m.group(1)} ({age} days ago)"
                    )
            except ValueError:
                warnings.append(
                    f"  WARN: {doc.name} — unparseable Last verified date: {m.group(1)!r}"
                )
        elif doc.name in _FRESHNESS_REQUIRED:
            warnings.append(f"  MISSING: {doc.name} — no 'Last verified:' marker found")

    if not warnings:
        print("==> freshness check ok")
        return

    strict = os.environ.get("RAVEN_SELF_CHECK_STRICT_FRESHNESS") == "1"
    print(f"==> freshness warnings ({'fatal' if strict else 'non-fatal'})")
    for w in warnings:
        print(w)
    if strict:
        raise SystemExit(
            "Stale or missing freshness markers in common/.claude/docs "
            "(RAVEN_SELF_CHECK_STRICT_FRESHNESS=1)."
        )


# Drift this repository is expected to carry: Raven installs itself, so some
# managed files differ from the template. Each entry is a reviewed decision; the
# gate fails on anything unlisted.
#
# `_APPROVED_CUSTOMIZATION`: permanent divergence, reported, verdict unaffected.
# `_RECONCILIATION_DEBT`: tracked drift, not endorsement. Each entry needs a
# tracking reference (`_validate_debt_entries`) and is named in every green run's
# message; `RAVEN_SELF_CHECK_STRICT_DEBT=1` makes it fail. No calendar expiry:
# a date gate turns red on unrelated branches, as the justfile `audit` recipe notes.
_APPROVED_CUSTOMIZATION: dict[str, str] = {
    "justfile": ("carries repo-only recipes (`hygiene`, `relaxation`) the template does not ship."),
    "pyproject.toml": (
        "this repo's own project config, necessarily richer than the starter "
        "config the template ships."
    ),
}

# Empty is the goal state, not an oversight: every entry that was here has been
# resolved (#170, #171). A new entry needs a tracking issue reference, which
# `_validate_debt_entries` enforces.
_RECONCILIATION_DEBT: dict[str, str] = {}


def _validate_debt_entries(debt: dict[str, str]) -> None:
    """Fail loudly if any reconciliation-debt entry has no tracking issue reference.

    A debt entry without one is a structural error, not a silent pass: nothing
    would hold it accountable, and it would look identical to permanent
    customization in every report this script prints. Called at module import
    time (below) so a broken table fails every self-check invocation that
    loads this script -- including test collection -- not only the runs that
    happen to reach `validate_upgrade_convergence`.
    """
    missing = sorted(path for path, issue in debt.items() if not issue or not issue.strip())
    if missing:
        raise SystemExit(
            "Reconciliation debt entry missing a tracking issue reference in "
            f"scripts/self-check.py's _RECONCILIATION_DEBT: {', '.join(missing)}. "
            "Add one (e.g. '#123'), or resolve the divergence and remove the entry."
        )


_validate_debt_entries(_RECONCILIATION_DEBT)

_DRIFT_CATEGORY = "Drift & freshness"
# The manifest records the commit a destination was installed from, so any commit
# landed after the last self-upgrade leaves this warning set. In a repo that
# installs itself, it self-chases forever and says nothing about convergence.
_SELF_CHASING_FINDING_IDS = {"doctor.drift.version"}


def _flagged_drift_paths(findings: list[dict]) -> set[str]:
    """Every path current findings flag as drift, before approval/debt classification.

    Keys on category and severity rather than a fixed set of finding ids: a drift
    finding added to doctor later should be reported loudly, not slip past an
    allowlist written before it existed.
    """
    flagged: set[str] = set()
    for finding in findings:
        if finding.get("category") != _DRIFT_CATEGORY:
            continue
        if finding.get("severity") not in ("warn", "error"):
            continue
        if finding.get("id") in _SELF_CHASING_FINDING_IDS:
            continue
        detail = finding.get("detail") or ""
        flagged.update(part.strip() for part in detail.split(",") if part.strip())
    return flagged


def unconverged_paths(findings: list[dict], approved: set[str]) -> list[str]:
    """Paths a post-upgrade `raven doctor` still flags as drift, minus approved ones."""
    return sorted(_flagged_drift_paths(findings) - approved)


def _classify_convergence(findings: list[dict]) -> tuple[list[str], list[str], list[str]]:
    """Split currently-flagged drift into (outstanding, customization, debt), each sorted.

    - outstanding: neither approved customization nor tracked debt -- fails the gate.
    - customization: matches `_APPROVED_CUSTOMIZATION` -- approved, does not affect
      the verdict.
    - debt: matches `_RECONCILIATION_DEBT` -- named individually in the success
      message and, in strict mode, fails the gate.
    """
    flagged = _flagged_drift_paths(findings)
    customization = sorted(flagged & _APPROVED_CUSTOMIZATION.keys())
    debt = sorted(flagged & _RECONCILIATION_DEBT.keys())
    approved = set(_APPROVED_CUSTOMIZATION) | set(_RECONCILIATION_DEBT)
    # Route the outstanding set through `unconverged_paths` rather than
    # re-deriving `sorted(flagged - approved)` here: that keeps the function the
    # convergence tests exercise on the production path, so they guard what
    # actually runs instead of a parallel copy of the same subtraction.
    outstanding = unconverged_paths(findings, approved)
    return outstanding, customization, debt


def _report_convergence(findings: list[dict]) -> None:
    """Report convergence for one `raven doctor` findings list; raise if it did not converge.

    Split out of `validate_upgrade_convergence` so the classification, success
    message, and strict-debt behavior are testable directly against a
    synthetic findings list, without shelling out to `raven doctor`.
    """
    outstanding, customization, debt = _classify_convergence(findings)
    if outstanding:
        for path in outstanding:
            print(f"  UNCONVERGED: {path}")
        raise SystemExit(
            "Self-upgrade left Raven-managed drift that is not in "
            "scripts/self-check.py's approved-customization or reconciliation-debt "
            f"lists: {', '.join(outstanding)}. Resolve the merge (see .raven/merge/), "
            "or add the path with a written reason if the divergence is intended."
        )

    if not debt:
        print(
            f"upgrade convergence ok -- {len(customization)} approved customization(s), "
            "no reconciliation debt remains"
        )
        return

    named = ", ".join(f"{path} ({_RECONCILIATION_DEBT[path]})" for path in debt)
    print(
        f"upgrade convergence ok -- {len(customization)} approved customization(s), "
        f"{len(debt)} reconciliation debt entry(ies) remain: {named}"
    )
    strict = os.environ.get("RAVEN_SELF_CHECK_STRICT_DEBT") == "1"
    print(f"==> reconciliation debt ({'fatal' if strict else 'non-fatal'})")
    for path in debt:
        print(f"  DEBT: {path} ({_RECONCILIATION_DEBT[path]})")
    if strict:
        raise SystemExit(
            "Reconciliation debt remains in scripts/self-check.py's "
            f"_RECONCILIATION_DEBT: {named} (RAVEN_SELF_CHECK_STRICT_DEBT=1). This is "
            "drift you likely did not introduce -- resolve the tracked issue(s), or "
            "omit RAVEN_SELF_CHECK_STRICT_DEBT for a non-fatal report."
        )


def validate_upgrade_convergence() -> None:
    """Assert the applied self-upgrade actually converged.

    `raven upgrade` exits 0 even when it leaves files needing a manual merge, so
    the exit-code check in run() cannot see an unresolved conflict. Ask doctor
    for the post-upgrade state instead of trusting the upgrade's own silence.
    """
    print("==> validate self-upgrade converged")
    result = subprocess.run(
        [sys.executable, str(RAVEN_SCRIPT), "--destination", ".", "doctor", "--json"],
        cwd=REPO_ROOT,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        text=True,
        capture_output=True,
        check=False,
    )
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        print(result.stdout, end="")
        print(result.stderr, end="")
        raise SystemExit(f"`raven doctor --json` did not emit parseable JSON: {exc}") from exc

    _report_convergence(report.get("findings", []))


def validate_guidance_docs() -> None:
    """Fail if `scripts/check-guidance.py` finds a broken relative Markdown link or a
    documented `raven` CLI flag/subcommand the argument parser does not define.

    Run as a subprocess (like ruff/pytest below), not imported, so this
    validator can also be invoked standalone -- see the script's own
    docstring. Placed with the other validators, before the self-upgrade
    steps, so a docs defect appears before a real upgrade is applied.
    """
    run(
        "guidance docs check",
        [sys.executable, str(REPO_ROOT / "scripts" / "check-guidance.py")],
    )


def validate_prose_budgets() -> None:
    """Run `check-prose.py` over the working tree, unstaged and untracked files included.

    That script reads the index, because the commit hook has to judge what is
    committed. Here the edits may not be staged yet, so stage them into a
    throwaway copy of the index and point the script at that.
    """
    index = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-path", "index"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    with tempfile.TemporaryDirectory() as tmp:
        scratch_index = Path(tmp) / "index"
        shutil.copyfile(index, scratch_index)
        env = {"GIT_INDEX_FILE": str(scratch_index)}
        run("collect the working tree for the prose budgets", ["git", "add", "-A"], env)
        run("prose budgets", [sys.executable, "scripts/check-prose.py"], env)


def run_type_check() -> None:
    """Run `pyright` when it's on PATH; otherwise skip with a loud, explicit notice.

    `just check` (this repo's own definition of the full gate) runs
    `check-fast typecheck test`, and `typecheck` is `pyright`. Matching that
    order here is why this runs after ruff and before the unit tests below.

    Not made mandatory: the dev group installs pyright, so `uv run` and CI
    always have it, but a contributor running this script from a bare
    interpreter may not. Run it when available; when it is not, say so
    instead of passing quietly, as `gate_run._recipe_finding` does for a
    recipe whose command is missing.
    """
    if shutil.which("pyright") is None:
        print("==> type check (skipped: pyright not found on PATH)")
        print("    Install the dev group to check types locally too:")
        print("    uv sync, or python -m pip install --group dev")
        return
    run("pyright", ["pyright"])


def main() -> int:
    """Run every self-check validation, a real self-upgrade, ruff, pyright when
    it is on PATH (skipped with a loud notice otherwise), then the unit tests.
    """
    validate_shared_docs_sync()
    validate_symlink_canonicality()
    validate_claude_import()
    validate_context_budget()
    validate_aggregate_budget()
    validate_rule_scoping()
    validate_skill_description_budget()
    validate_prose_style()
    validate_prose_budgets()
    warn_stale_docs()
    validate_installed_shape()
    validate_guidance_docs()
    run(
        "RAVEN self-upgrade dry run",
        [sys.executable, str(RAVEN_SCRIPT), "--destination", ".", "upgrade", "--dry-run"],
    )
    run(
        "RAVEN self-upgrade apply",
        [sys.executable, str(RAVEN_SCRIPT), "--destination", ".", "upgrade"],
    )
    validate_installed_shape()
    validate_upgrade_convergence()
    # ruff is a PATH binary, not a module Raven's dev group installs (the
    # justfile's `lint`/`fmt-check` recipes call it the same way), so invoke it
    # by name rather than as `sys.executable -m ruff` -- the latter breaks
    # under any interpreter that lacks ruff importable as a module, including
    # the uv dev-group venv this script is documented to run under (issue #168).
    run("ruff format check", ["ruff", "format", "--check", "."])
    run("ruff lint", ["ruff", "check", "."])
    run_type_check()
    # Unlike ruff above, `sys.executable -m pytest` is intentional here, not an
    # oversight: the documented contributor invocation is
    # `uv run --group dev python scripts/self-check.py`, which launches this
    # script under a uv-resolved venv with the dev dependency group (including
    # pytest) installed. `sys.executable` guarantees the pytest subprocess runs
    # under the same interpreter/environment self-check.py itself is running
    # under, rather than resolving a possibly-different bare python/python3 on
    # PATH that might lack pytest or the dev dependencies (issue #168).
    # `-n 4` matches `just test`: the suite is subprocess-bound, so 4 xdist workers
    # cut the wall time by more than half.
    run("unit tests", [sys.executable, "-m", "pytest", "-n", "4", "tests"])
    print("RAVEN self-check passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
