import contextlib
import io
import os
import re
import shutil
import subprocess
import unittest

from helpers import REPO_ROOT, RavenTestCase, raven


def section_region(text_lower, heading):
    """Return the slice of ``text_lower`` from ``heading`` up to the next
    ``## `` heading outside a fenced code block (or end of string).

    ``heading`` must already be a lowercase ``## ...`` string, since callers
    pass a pre-lowered copy of the document. Single module-level helper used
    by every skill-guidance test class below -- previously this existed as
    four near-duplicate copies under two names and two signatures.

    Fenced blocks are skipped because several skills document a markdown
    template inside a fence, and the template's own ``## `` lines would
    otherwise end the region at the first one, silently shrinking it to the
    prose above the fence. That misfires in both directions: an ``assertIn``
    fails confusingly for a phrase that is in the section, and an
    ``assertNotIn`` passes for a phrase sitting just past the cut.

    Fence tracking is deliberately simple -- any line whose first non-space
    characters are ``` or ~~~ toggles the state. A fence opened with a longer
    run to embed a shorter one would defeat it; no shipped skill does that,
    and the alternative is a markdown parser in a test helper.
    """
    start = text_lower.find(heading)
    if start == -1:
        raise AssertionError(f"expected a {heading!r} section")
    body_start = start + len(heading)
    in_fence = False
    position = 0
    for line in text_lower[body_start:].splitlines(keepends=True):
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
        elif not in_fence and line.startswith("## "):
            return text_lower[start : body_start + position]
        position += len(line)
    return text_lower[start:]


class SectionRegionTests(unittest.TestCase):
    """Guards the helper every skill-guidance test below depends on.

    Its failure mode is silent: a region cut short still supports assertions,
    it just answers them about less of the document than the caller meant.
    """

    def test_fenced_headings_do_not_end_the_region(self):
        text = "## shape\n\n```markdown\n## goal\n\n## scope\n```\n\nafter the fence\n\n## next\n"
        region = section_region(text, "## shape")

        self.assertIn("## scope", region, "a heading inside the fence must not cut the region")
        self.assertIn("after the fence", region, "prose below the fence belongs to the section")
        self.assertNotIn("## next", region, "the real next heading still ends the region")

    def test_unfenced_heading_still_ends_the_region(self):
        region = section_region("## one\n\nbody\n\n## two\n\nother\n", "## one")

        self.assertIn("body", region)
        self.assertNotIn("other", region)

    def test_missing_heading_is_an_explicit_failure(self):
        with self.assertRaises(AssertionError):
            section_region("## one\n\nbody\n", "## absent")


SKILLS_DIR = REPO_ROOT / "common" / ".claude" / "skills"

#: Shipped skills allowed to pin a model, mapped to the reason. Empty by
#: design -- see the class docstring below and issue #208.
MODEL_PINNED_SKILLS: dict[str, str] = {}


# `ContextHygieneSkillTests` (four tests) left with `raven-context-hygiene` on
# 2026-09-02: the skill was a no-op on both hosts, so its coverage has no
# replacement.  # raven-hygiene: allow


class SkillModelOverrideTests(unittest.TestCase):
    """A shipped skill must not pin `model:` without a recorded reason.

    Claude Code documents the field as turn-scoped, not skill-scoped: "The
    override applies for the rest of the current turn and is not saved to
    settings; the session model resumes on your next prompt"
    (code.claude.com/docs/en/skills.md, fetched 2026-08-13). So `model: haiku`
    on a skill does not buy a cheap skill -- it downgrades every step that
    follows it in the same turn, including the review and verification work a
    Raven skill most often precedes. None of the shipped skills is terminal:
    even the end-of-unit ones (`raven-commit`, `raven-doc-sync`) are
    routinely invoked mid-turn with work still to come.

    A future skill that genuinely wants a smaller model should either accept
    that turn-wide scope deliberately and register here, or use `context:
    fork`, which scopes the model to a forked subagent instead.
    """

    def _skill_files(self):
        files = sorted(SKILLS_DIR.glob("*/SKILL.md"))
        self.assertNotEqual(files, [], f"no shipped skills found under {SKILLS_DIR}")
        return files

    def test_no_shipped_skill_pins_a_model_without_a_recorded_reason(self):
        for path in self._skill_files():
            with self.subTest(skill=path.parent.name):
                pinned = re.search(
                    r"^model:\s*(\S+)", path.read_text(encoding="utf-8"), re.MULTILINE
                )
                if path.parent.name in MODEL_PINNED_SKILLS:
                    self.assertIsNotNone(
                        pinned, "listed in MODEL_PINNED_SKILLS but pins no model -- drop the entry"
                    )
                    continue
                self.assertIsNone(
                    pinned,
                    f"{path.parent.name} pins model: {pinned.group(1) if pinned else ''} -- the "
                    "override lasts the rest of the turn, not just the skill (issue #208). "
                    "Remove it, use context: fork, or register it in MODEL_PINNED_SKILLS.",
                )


class SkillsTests(RavenTestCase):
    def test_existing_claude_skills_directory_gets_raven_skill_files(self):
        existing = self.destination / ".claude" / "skills" / "existing-skill"
        existing.mkdir(parents=True)
        (existing / "SKILL.md").write_text("existing\n", encoding="utf-8")

        entries = raven.entries_for_destination(
            self.template,
            self.excludes,
            raven.load_config(self.destination),
            self.destination,
        )
        classification = raven.classify(
            self.template,
            self.destination,
            self.excludes,
            raven.load_config(self.destination),
            entries=entries,
        )

        self.assertIn(".claude/skills/raven-tool-bootstrap/SKILL.md", classification.will_copy)
        self.assertNotIn(".claude/skills", classification.unknown_existing)

    def test_copy_into_existing_claude_skills_directory_preserves_existing_content(self):
        existing = self.destination / ".claude" / "skills" / "existing-skill"
        existing.mkdir(parents=True)
        (existing / "SKILL.md").write_text("existing\n", encoding="utf-8")
        entries = raven.entries_for_destination(
            self.template,
            self.excludes,
            raven.load_config(self.destination),
            self.destination,
        )
        path = ".claude/skills/raven-tool-bootstrap/SKILL.md"

        raven.copy_paths(
            self.template,
            self.destination,
            [path],
            raven.load_config(self.destination),
            entries=entries,
        )

        self.assertEqual((existing / "SKILL.md").read_text(encoding="utf-8"), "existing\n")
        self.assertTrue((self.destination / path).is_file())

    def test_install_writes_real_files_not_a_symlink(self):
        # #274: a destination never receives the template's `.claude/skills`
        # symlink -- it does not survive a checkout without symlink support.
        with contextlib.redirect_stdout(io.StringIO()):
            rc = raven._run(
                self.destination, raven.load_config(self.destination), "python", False, False, []
            )

        self.assertEqual(rc, 0)
        skills = self.destination / ".claude" / "skills"
        self.assertFalse(skills.is_symlink())
        installed = skills / "raven-commit" / "SKILL.md"
        self.assertTrue(installed.is_file())
        self.assertFalse(installed.is_symlink())
        manifest = raven.load_manifest(self.destination)["files"]
        self.assertIn(".claude/skills/raven-commit/SKILL.md", manifest)
        self.assertNotIn(".claude/skills", manifest)

    def test_upgrade_migrates_a_legacy_symlink_to_real_files(self):
        # The pre-#274 shape: upgrade must unlink it *and* write the copies.
        # Classification sees those copies through the link as `identical`
        # unless it accounts for the legacy shape, which would unlink the
        # symlink and leave Claude Code with no skills at all.
        with contextlib.redirect_stdout(io.StringIO()):
            raven._run(
                self.destination, raven.load_config(self.destination), "python", False, False, []
            )
        skills = self.destination / ".claude" / "skills"
        shutil.rmtree(skills)
        skills.symlink_to("../.agents/skills")
        manifest = raven.load_manifest(self.destination)
        manifest["files"] = {
            key: value
            for key, value in manifest["files"].items()
            if not key.startswith(".claude/skills/")
        }
        manifest["files"][".claude/skills"] = {
            "kind": "symlink",
            "target": "../.agents/skills",
            "sourceSha256": "0" * 64,
            "installedSha256": "0" * 64,
        }
        raven.save_manifest(self.destination, manifest)

        with contextlib.redirect_stdout(io.StringIO()):
            rc = raven._run(
                self.destination, raven.load_config(self.destination), "python", False, False, []
            )

        self.assertEqual(rc, 0)
        self.assertFalse(skills.is_symlink())
        self.assertTrue((skills / "raven-commit" / "SKILL.md").is_file())
        files = raven.load_manifest(self.destination)["files"]
        self.assertNotIn(".claude/skills", files)
        self.assertIn(".claude/skills/raven-commit/SKILL.md", files)

    def test_a_custom_skills_symlink_is_refused_and_left_intact(self):
        shared = self.destination / "shared-skills" / "team-skill"
        shared.mkdir(parents=True)
        (shared / "SKILL.md").write_text("# team\n", encoding="utf-8")
        (self.destination / ".claude").mkdir(exist_ok=True)
        skills = self.destination / ".claude" / "skills"
        if skills.is_symlink() or skills.exists():
            shutil.rmtree(skills) if not skills.is_symlink() else skills.unlink()
        skills.symlink_to("../shared-skills")

        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = raven._run(
                self.destination, raven.load_config(self.destination), "python", False, False, []
            )

        self.assertNotEqual(rc, 0)
        self.assertTrue(skills.is_symlink())
        self.assertEqual(os.readlink(skills), "../shared-skills")
        self.assertEqual(sorted(p.name for p in shared.parent.iterdir()), ["team-skill"])

    def test_a_project_owned_skill_is_mirrored_once(self):
        # A skill the project owns is not a template entry, so per-file
        # copying alone would drop it from Claude Code's only skills path.
        with contextlib.redirect_stdout(io.StringIO()):
            raven._run(
                self.destination, raven.load_config(self.destination), "python", False, False, []
            )
        source = self.destination / ".agents" / "skills" / "project-thing" / "SKILL.md"
        source.parent.mkdir(parents=True)
        source.write_text("project skill v1\n", encoding="utf-8")

        with contextlib.redirect_stdout(io.StringIO()):
            raven._run(
                self.destination, raven.load_config(self.destination), "python", False, False, []
            )

        mirrored = self.destination / ".claude" / "skills" / "project-thing" / "SKILL.md"
        self.assertEqual(mirrored.read_text(encoding="utf-8"), "project skill v1\n")
        # Untracked: Raven copies it but does not own it.
        self.assertNotIn(
            ".claude/skills/project-thing/SKILL.md", raven.load_manifest(self.destination)["files"]
        )

    def test_a_diverged_project_skill_copy_is_reported_not_overwritten(self):
        # Both sides are the destination's, and Raven cannot tell which is
        # current. Overwriting from `.agents/skills` destroyed real content
        # in the field: a tool installs a Claude-flavoured skill under
        # `.claude/skills` and an older copy under `.agents/skills`.
        with contextlib.redirect_stdout(io.StringIO()):
            raven._run(
                self.destination, raven.load_config(self.destination), "python", False, False, []
            )
        source = self.destination / ".agents" / "skills" / "tool-thing" / "SKILL.md"
        source.parent.mkdir(parents=True)
        source.write_text("older codex-flavoured copy\n", encoding="utf-8")
        copy = self.destination / ".claude" / "skills" / "tool-thing" / "SKILL.md"
        copy.parent.mkdir(parents=True)
        copy.write_text("newer claude-flavoured copy\n", encoding="utf-8")
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            rc = raven._run(
                self.destination, raven.load_config(self.destination), "python", False, False, []
            )

        self.assertEqual(rc, 0)
        self.assertEqual(copy.read_text(encoding="utf-8"), "newer claude-flavoured copy\n")
        self.assertIn(".claude/skills/tool-thing/SKILL.md", output.getvalue())
        self.assertIn("differ from their .agents/skills source", output.getvalue())

    def test_a_mirror_git_already_ignores_gets_no_redundant_entry(self):
        # A repo that ignores `.claude/` wholesale would otherwise collect
        # one .gitignore line per skill, none of which change anything.
        subprocess.run(
            ["git", "init", "--quiet", str(self.destination)], check=True, capture_output=True
        )
        (self.destination / ".gitignore").write_text(
            ".agents/skills/toolskill/\n.claude/\n", encoding="utf-8"
        )
        source = self.destination / ".agents" / "skills" / "toolskill" / "SKILL.md"
        source.parent.mkdir(parents=True)
        source.write_text("tool installed\n", encoding="utf-8")

        with contextlib.redirect_stdout(io.StringIO()):
            rc = raven._run(
                self.destination, raven.load_config(self.destination), "python", False, False, []
            )

        self.assertEqual(rc, 0)
        gitignore = (self.destination / ".gitignore").read_text(encoding="utf-8")
        self.assertNotIn("mirrors of untracked", gitignore)
        self.assertNotIn(".claude/skills/toolskill/", gitignore)

    def test_hook_bytecode_is_gitignored(self):
        # Raven's own hooks and scripts are Python, so importing one leaves
        # __pycache__ beside it. A non-Python destination has no reason to
        # ignore that, and 14 of 14 installs were carrying the junk -- two
        # with .pyc files committed by a broad `git add`.
        with contextlib.redirect_stdout(io.StringIO()):
            rc = raven._run(
                self.destination, raven.load_config(self.destination), "python", False, False, []
            )

        self.assertEqual(rc, 0)
        gitignore = (self.destination / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("__pycache__/", gitignore.splitlines())
        # Idempotent: a second apply does not append it again.
        with contextlib.redirect_stdout(io.StringIO()):
            raven._run(
                self.destination, raven.load_config(self.destination), "python", False, False, []
            )
        self.assertEqual(
            (self.destination / ".gitignore").read_text(encoding="utf-8").count("__pycache__/"), 1
        )

    def test_a_claude_only_skill_is_never_removed(self):
        # The mirror copies one way. A skill placed directly under
        # `.claude/skills`, with no `.agents/skills` counterpart, is the
        # destination's own file and Raven leaves it alone.
        claude_only = self.destination / ".claude" / "skills" / "claude-only" / "SKILL.md"
        claude_only.parent.mkdir(parents=True)
        claude_only.write_text("claude only\n", encoding="utf-8")

        with contextlib.redirect_stdout(io.StringIO()):
            rc = raven._run(
                self.destination, raven.load_config(self.destination), "python", False, False, []
            )

        self.assertEqual(rc, 0)
        self.assertEqual(claude_only.read_text(encoding="utf-8"), "claude only\n")

    def test_a_gitignored_source_skill_gets_a_gitignored_mirror(self):
        # A machine-local skill (a tool installs its own, and the project
        # gitignores them) must still reach Claude Code, but its mirror must
        # not become the thing a broad `git add` publishes.
        subprocess.run(
            ["git", "init", "--quiet", str(self.destination)], check=True, capture_output=True
        )
        (self.destination / ".gitignore").write_text(
            ".agents/skills/toolskill/\n", encoding="utf-8"
        )
        source = self.destination / ".agents" / "skills" / "toolskill" / "SKILL.md"
        source.parent.mkdir(parents=True)
        source.write_text("tool installed\n", encoding="utf-8")

        with contextlib.redirect_stdout(io.StringIO()):
            rc = raven._run(
                self.destination, raven.load_config(self.destination), "python", False, False, []
            )

        self.assertEqual(rc, 0)
        mirrored = self.destination / ".claude" / "skills" / "toolskill" / "SKILL.md"
        self.assertEqual(mirrored.read_text(encoding="utf-8"), "tool installed\n")
        ignored = subprocess.run(
            ["git", "-C", str(self.destination), "check-ignore", ".claude/skills/toolskill/"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(ignored.returncode, 0, "the mirror of an untracked skill must be ignored")
        # A tracked skill's mirror is left tracked: only the untracked ones
        # get an entry, and they share one block rather than one each.
        gitignore = (self.destination / ".gitignore").read_text(encoding="utf-8")
        self.assertNotIn(".claude/skills/raven-commit/", gitignore)
        self.assertEqual(gitignore.count("mirrors of untracked"), 1)

    def test_a_gitignored_non_ascii_skill_gets_a_gitignored_mirror(self):
        # git quotes non-ASCII paths in check-ignore output unless it is
        # asked for NUL-delimited output, so a name like `café` must still
        # match its own ignore rule.
        subprocess.run(
            ["git", "init", "--quiet", str(self.destination)], check=True, capture_output=True
        )
        skill = "café"
        (self.destination / ".gitignore").write_text(f".agents/skills/{skill}/\n", encoding="utf-8")
        source = self.destination / ".agents" / "skills" / skill / "SKILL.md"
        source.parent.mkdir(parents=True)
        source.write_text("tool installed\n", encoding="utf-8")

        with contextlib.redirect_stdout(io.StringIO()):
            rc = raven._run(
                self.destination, raven.load_config(self.destination), "python", False, False, []
            )

        self.assertEqual(rc, 0)
        ignored = subprocess.run(
            ["git", "-C", str(self.destination), "check-ignore", f".claude/skills/{skill}/"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            ignored.returncode, 0, "the mirror of a non-ASCII ignored skill must be ignored"
        )


class AntipatternRegistrySkillTests(unittest.TestCase):
    """Guards the anti-pattern registry and its promotion wiring into
    raven-review-pr, added for issue #123.

    Reads the canonical sources directly (not the installed root copies)
    since `common/` is where edits must land.
    """

    def setUp(self):
        registry_path = REPO_ROOT / "common" / ".claude" / "docs" / "raven-antipatterns.md"
        self.registry = registry_path.read_text(encoding="utf-8")

        review_pr_path = (
            REPO_ROOT / "common" / ".agents" / "skills" / "raven-review-pr" / "SKILL.md"
        )
        self.review_pr = review_pr_path.read_text(encoding="utf-8")

    def test_registry_ships_no_prescribed_patterns(self):
        entry_headings = self.registry.count("\n### ")
        self.assertEqual(
            entry_headings,
            1,
            "expected exactly one illustrative template entry and no "
            "prescribed anti-patterns shipped in the canonical template",
        )

    def test_review_pr_gains_a_step_referencing_the_registry_by_path(self):
        self.assertIn(".claude/docs/raven-antipatterns.md", self.review_pr)
        self.assertTrue(
            (REPO_ROOT / "common" / ".claude" / "docs" / "raven-antipatterns.md").is_file(),
            "the registry path review-pr cites must resolve to a shipped file",
        )


class AntipatternRegistrySymlinkTests(unittest.TestCase):
    """Guards the per-file symlink from every language tree into the
    canonical on-demand registry docs (anti-pattern registry, issue #123;
    precedent log).

    This duplicates part of what `scripts/self-check.py`'s
    `validate_symlink_canonicality()` checks once the path is added to its
    hand-maintained `_TREE_SYMLINKS_TO_COMMON` list -- but it does not
    depend on that list being kept in sync. The list is exactly the
    fragile part (a shared doc added without a matching list entry is
    silently never checked by self-check), so a pytest test that hardcodes
    the invariant directly has independent value: it runs in the fast
    inner loop and on every CI job, and it fails even if the list entry
    is forgotten entirely.
    """

    def test_all_language_trees_symlink_to_the_canonical_registry(self):
        language_dirs = [
            "dotfiles",
            "elixir",
            "generic",
            "go",
            "lua",
            "python",
            "ruby",
            "rust",
            "swift",
            "typescript",
        ]
        for doc in ("raven-antipatterns.md", "raven-precedents.md"):
            canonical = (REPO_ROOT / "common" / ".claude" / "docs" / doc).resolve()
            self.assertTrue(canonical.is_file(), f"expected the canonical {doc} to exist")
            for lang in language_dirs:
                path = REPO_ROOT / lang / ".claude" / "docs" / doc
                with self.subTest(doc=doc, lang=lang):
                    self.assertTrue(
                        path.is_symlink(), f"{path} should be a symlink, not a real file"
                    )
                    self.assertEqual(
                        path.resolve(),
                        canonical,
                        f"{path} should resolve to the canonical common/ file",
                    )


class PrecedentLogTests(unittest.TestCase):
    """Guards the owner-only authority and ask-or-cite rule of the precedent log."""

    def setUp(self):
        path = REPO_ROOT / "common" / ".claude" / "docs" / "raven-precedents.md"
        self.lower = path.read_text(encoding="utf-8").lower()

    def test_entry_format_names_every_field(self):
        region = section_region(self.lower, "## entry format")
        for field_name in ("decision", "scope", "decided", "reconsider when"):
            with self.subTest(field=field_name):
                self.assertIn(f"**{field_name}**", region)


class TaskCompleteSkillTests(unittest.TestCase):
    """Guards the design-intent capture added for issue #122.

    Reads the canonical skill source directly (not the installed root
    copy) since `common/.agents/skills/` is where edits must land.
    """

    def setUp(self):
        path = REPO_ROOT / "common" / ".agents" / "skills" / "raven-task-complete" / "SKILL.md"
        self.content = path.read_text(encoding="utf-8")
        self.lowered = self.content.lower()

    def test_process_requires_dispositioning_discovered_work(self):
        # The gate: without a step here, nothing forces the agent to account for
        # findings at the one moment it still has full recall of them.
        region = section_region(self.lowered, "## process")
        self.assertIn(
            "raven-triage-discovery",
            region,
            "expected a Process step routing discovered work to raven-triage-discovery",
        )


class DebloatSkillTests(unittest.TestCase):
    """Guards the subtractive-maintenance skill added for issue #124.

    Reads the canonical skill source directly (not the installed root
    copy) since `common/.agents/skills/` is where edits must land.
    """

    def setUp(self):
        path = REPO_ROOT / "common" / ".agents" / "skills" / "raven-debloat" / "SKILL.md"
        self.content = path.read_text(encoding="utf-8")
        self.lowered = self.content.lower()

    def test_declares_the_required_sections(self):
        for heading in (
            "## skip when",
            "## required constraints",
            "## process",
            "## preflight",
            "## reduction hierarchy",
            "## anti-gaming self-audit",
            "## stop conditions",
            "## output",
        ):
            with self.subTest(heading=heading):
                self.assertIn(heading, self.lowered)

    def test_composition_with_sibling_skills_is_stated_by_name(self):
        self.assertIn("raven-write-tests", self.content)
        self.assertIn("raven-safe-refactor", self.content)


class TriageDiscoverySkillTests(unittest.TestCase):
    """Guards the discovered-work disposition contract.

    Reads the canonical skill source directly (not the installed root
    copy) since `common/.agents/skills/` is where edits must land.
    """

    def setUp(self):
        path = REPO_ROOT / "common" / ".agents" / "skills" / "raven-triage-discovery" / "SKILL.md"
        self.content = path.read_text(encoding="utf-8")
        self.lowered = self.content.lower()

    def test_declares_the_required_sections(self):
        for heading in (
            "## skip when",
            "## required constraints",
            "## dispositions",
            "## filing",
            "## rationalization check",
            "## output",
        ):
            with self.subTest(heading=heading):
                self.assertIn(heading, self.lowered)


class IssueSkillTriageReferenceTests(unittest.TestCase):
    """Both issue skills must delegate the disposition decision.

    The rule they used to own -- "if new durable work is discovered: create
    follow-up issues" -- left `durable` undefined, and these skills are
    platform-gated, so neither ships at platform=none. The definition lives
    in raven-triage-discovery; these skills supply only tracker mechanics.
    """

    SKILLS_DIR = REPO_ROOT / "common" / ".agents" / "skills"

    def _skill(self, name):
        return (self.SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8").lower()

    def test_both_issue_skills_route_discovered_work_to_the_triage_skill(self):
        for name in ("raven-github-issues", "raven-gitlab-issues"):
            with self.subTest(skill=name):
                self.assertIn(
                    "raven-triage-discovery",
                    self._skill(name),
                    "issue skill must route discovered work to "
                    "raven-triage-discovery rather than restating a vague rule",
                )


class SubagentOutOfScopeContractTests(unittest.TestCase):
    """Every shipped reviewer agent must return out-of-scope findings.

    Nothing else keeps `common/.claude/agents/*.md` and
    `common/.codex/agents/*.toml` in sync -- they carry the same prose in
    two formats, so a change applied to one silently diverges from the
    other. This class is the only guard on that pair.
    """

    CLAUDE_DIR = REPO_ROOT / "common" / ".claude" / "agents"
    CODEX_DIR = REPO_ROOT / "common" / ".codex" / "agents"
    REQUIRED = "## out of scope findings"

    def test_both_adapter_trees_ship_the_same_agents(self):
        claude = {p.stem for p in self.CLAUDE_DIR.glob("raven-*.md")}
        codex = {p.stem for p in self.CODEX_DIR.glob("raven-*.toml")}
        self.assertTrue(claude, "expected common/.claude/agents to ship raven-* agents")
        self.assertEqual(
            claude,
            codex,
            "adapter agent trees have diverged; one harness would ship a reviewer the other lacks",
        )

    def test_every_agent_requires_the_out_of_scope_section(self):
        paths = sorted(self.CLAUDE_DIR.glob("raven-*.md")) + sorted(
            self.CODEX_DIR.glob("raven-*.toml")
        )
        self.assertTrue(paths, "expected shipped raven-* agent contracts")
        for path in paths:
            with self.subTest(agent=f"{path.parent.name}/{path.name}"):
                self.assertIn(
                    self.REQUIRED,
                    path.read_text(encoding="utf-8").lower(),
                    "agent contract must require an '## Out Of Scope Findings' "
                    "section; without it the parent silently absorbs whatever "
                    "the sub-agent noticed but was not asked about",
                )


class AdapterNeutralScriptReferenceTests(unittest.TestCase):
    """`.agents/skills/` is the agent-neutral canonical tree (see
    `.claude/docs/raven-agent-compatibility.md`), but the helper scripts it
    invokes are installed per adapter: `.claude/scripts/` for Claude Code and
    `.codex/scripts/` for Codex. A canonical skill that names only the Claude
    path sends a Codex-only install at a file that was never installed.

    `raven-skeleton` established the fix: name both adapter paths wherever a
    helper script is invoked. This test holds every canonical skill to it.
    """

    SKILLS_DIR = REPO_ROOT / "common" / ".agents" / "skills"

    def test_every_skill_naming_a_claude_script_also_names_the_codex_one(self):
        offenders = []
        for skill in sorted(self.SKILLS_DIR.glob("*/SKILL.md")):
            text = skill.read_text(encoding="utf-8")
            claude_scripts = set(re.findall(r"\.claude/scripts/([\w.-]+)", text))
            codex_scripts = set(re.findall(r"\.codex/scripts/([\w.-]+)", text))
            missing = claude_scripts - codex_scripts
            if missing:
                offenders.append(f"{skill.parent.name}: {', '.join(sorted(missing))}")
        self.assertEqual(
            offenders,
            [],
            "canonical skills naming a .claude/scripts/ helper without its "
            ".codex/scripts/ counterpart (Codex-only installs would follow a "
            f"path that does not exist): {offenders}",
        )

    def test_the_adapter_script_directories_ship_the_same_helpers(self):
        # The branch the skills document is only honest if both adapters
        # actually ship the helper. Compare the shipped trees, not the prose.
        claude = {p.name for p in (REPO_ROOT / "common" / ".claude" / "scripts").glob("raven-*")}
        codex = {p.name for p in (REPO_ROOT / "common" / ".codex" / "scripts").glob("raven-*")}
        self.assertTrue(claude, "expected common/.claude/scripts to ship raven-* helpers")
        self.assertEqual(
            claude,
            codex,
            "adapter script trees have diverged; a skill branching on adapter "
            "would point Codex at a helper it never receives",
        )


class SecurityReviewSkillTests(unittest.TestCase):
    """Guards issue #161: the Required Constraints bullets must name each
    Semgrep interface (MCP scan, MCP custom-rule, CLI) with the invocation
    it actually supports, instead of presenting `--config auto` and `p/*`
    registry ruleset names as if they were arguments to the MCP scan tool.

    Reads the canonical skill source directly (not an installed copy),
    since `common/.agents/skills/` is where edits must land. Assertions
    pin Raven's own prose hygiene -- something Raven owns and can always
    fix -- not the third-party Semgrep MCP server's argument schema, which
    is out of Raven's control and deliberately left unpinned (see issue
    #161's non-goals).
    """

    def setUp(self):
        path = REPO_ROOT / "common" / ".agents" / "skills" / "raven-security-review" / "SKILL.md"
        self.content = path.read_text(encoding="utf-8")
        self.lowered = self.content.lower()

    def test_mcp_scan_tool_never_appears_with_a_cli_config_flag_or_ruleset(self):
        # `mcp__semgrep__semgrep_scan` (and its `_with_custom_rule` sibling,
        # a substring match) take no config argument -- neither must ever
        # share a line with a `--config` flag or a `p/*` registry ruleset
        # name, both of which are CLI-only forms.
        for line in self.content.splitlines():
            if "mcp__semgrep__semgrep_scan" not in line:
                continue
            self.assertNotIn(
                "--config",
                line,
                f"MCP scan bullet must not carry a CLI --config flag: {line!r}",
            )
            self.assertNotRegex(
                line,
                r"`p/[\w-]+`",
                f"MCP scan bullet must not carry a CLI p/* ruleset name: {line!r}",
            )

    def test_config_and_ruleset_forms_appear_only_in_cli_context(self):
        for line in self.content.splitlines():
            if "--config" not in line and not re.search(r"`p/[\w-]+`", line):
                continue
            self.assertIn(
                "CLI",
                line,
                f"--config/p/* forms must be presented in a CLI-labeled bullet: {line!r}",
            )
            self.assertRegex(
                line,
                r"semgrep --config",
                f"expected the bare `semgrep --config ...` CLI invocation form: {line!r}",
            )

    def test_custom_rule_tool_is_named(self):
        region = section_region(self.lowered, "## required constraints")
        self.assertIn("semgrep_scan_with_custom_rule", region)


# raven-hygiene: allow -- doc-wording pins removed per owner decision
if __name__ == "__main__":
    unittest.main()
