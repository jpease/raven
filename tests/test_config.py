import argparse
import contextlib
import io
import subprocess
import sys
import tomllib
import unittest

from helpers import REPO_ROOT, RavenTestCase, raven
from raven_lib.config import (
    append_missing_config_sections,
    has_gemini_section,
    migrate_gemini_config,
    missing_config_sections,
    sync_config_sections,
    update_config_optional_mcp,
)


class BuildConfigTests(unittest.TestCase):
    def test_empty_raw_yields_defaults(self):
        config = raven.build_config({}, exists=False)
        self.assertFalse(config.exists)
        self.assertIsNone(config.template)
        self.assertFalse(config.include_readme)
        # Empty/absent config is the canonical "unset" case -- distinct from
        # the explicit string "none" (#173).
        self.assertIsNone(config.platform)
        self.assertEqual(config.exclude_paths, [])
        self.assertEqual(config.components, raven.DEFAULT_COMPONENTS)
        # Must not alias the module-level defaults.
        self.assertIsNot(config.components, raven.DEFAULT_COMPONENTS)
        self.assertEqual(config.antigravity_components, raven.DEFAULT_ANTIGRAVITY_COMPONENTS)
        self.assertIsNot(config.antigravity_components, raven.DEFAULT_ANTIGRAVITY_COMPONENTS)
        self.assertTrue(all(v is False for v in raven.DEFAULT_ANTIGRAVITY_COMPONENTS.values()))

    def test_antigravity_component_overrides_merge_over_defaults(self):
        config = raven.build_config(
            {"components": {"antigravity": {"hooks": True, "mcp": True}}},
            exists=True,
        )
        self.assertTrue(config.antigravity_components["hooks"])
        self.assertTrue(config.antigravity_components["mcp"])
        self.assertFalse(config.antigravity_components["scripts"])
        self.assertFalse(config.antigravity_components["subagents"])

    def test_antigravity_component_excluded(self):
        config_default = raven.build_config({}, exists=False)
        for path in (
            ".agents/hooks.json",
            ".agents/hooks/raven-agy-hook.py",
            ".agents/scripts/raven-skeleton.py",
            ".agents/agents/raven-code-reviewer.md",
            ".agents/plugins/raven/mcp_config.json",
        ):
            with self.subTest(path=path):
                self.assertTrue(raven.antigravity_component_excluded(path, config_default))
                self.assertTrue(raven.component_disabled(path, config_default))
        for path in ("AGENTS.md", ".agents/skills/raven-plan/SKILL.md", ".claude/settings.json"):
            with self.subTest(path=path):
                self.assertFalse(raven.antigravity_component_excluded(path, config_default))

        config_enabled = raven.build_config(
            {
                "components": {
                    "antigravity": dict.fromkeys(raven.DEFAULT_ANTIGRAVITY_COMPONENTS, True)
                }
            },
            exists=True,
        )
        self.assertFalse(raven.component_disabled(".agents/hooks.json", config_enabled))
        self.assertFalse(
            raven.component_disabled(".agents/plugins/raven/plugin.json", config_enabled)
        )

    def test_unmigrated_gemini_section_is_read_as_antigravity(self):
        # An upgrade reads the config before it rewrites it, so the same run
        # must already install what the migrated section will say.
        config = raven.build_config(
            {"components": {"gemini": {"settings": True, "hooks": True, "rules": True}}},
            exists=True,
        )
        self.assertEqual(
            config.antigravity_components,
            {"hooks": True, "scripts": False, "subagents": False, "mcp": True},
        )

    def test_antigravity_section_wins_over_a_leftover_gemini_section(self):
        config = raven.build_config(
            {"components": {"gemini": {"hooks": True}, "antigravity": {"hooks": False}}},
            exists=True,
        )
        self.assertFalse(config.antigravity_components["hooks"])

    def test_non_boolean_gemini_value_fails_closed(self):
        with self.assertRaises(raven.ConfigError):
            raven.build_config({"components": {"gemini": {"hooks": "yes"}}}, exists=True)


class MigrateGeminiSectionTests(unittest.TestCase):
    TEMPLATE = raven.default_config_text("python", False)

    def _legacy(self, **values):
        lines = "".join(f"{key} = {str(value).lower()}\n" for key, value in values.items())
        return (
            '[components.codex]\nhooks = true\n\n[components.gemini]\n# old comment\n'
            f"{lines}\n[exclude]\npaths = []\n"
        )

    def test_rewrites_counterpart_keys_and_drops_the_rest(self):
        text = self._legacy(root_instructions=True, settings=True, hooks=True, rules=True)
        updated, migrated = raven.migrate_gemini_section(text, self.TEMPLATE)
        self.assertEqual(migrated, {"hooks": True, "mcp": True})
        self.assertNotIn("[components.gemini]", updated)
        parsed = tomllib.loads(updated)
        self.assertEqual(
            parsed["components"]["antigravity"],
            {"hooks": True, "scripts": False, "subagents": False, "mcp": True},
        )
        self.assertEqual(parsed["components"]["codex"], {"hooks": True})
        self.assertEqual(parsed["exclude"], {"paths": []})

    def test_each_header_spelling_migrates_like_the_canonical_one(self):
        text = self._legacy(hooks=True)
        canonical = raven.migrate_gemini_section(text, self.TEMPLATE)
        self.assertEqual(canonical[1], {"hooks": True})
        for spelling in (
            "[ components.gemini ]",
            '["components".gemini]',
            '[components."gemini"]',
            "[components . 'gemini']",
        ):
            with self.subTest(spelling=spelling):
                spelled = text.replace("[components.gemini]", spelling)
                self.assertEqual(raven.migrate_gemini_section(spelled, self.TEMPLATE), canonical)

    def test_a_config_without_the_gemini_table_is_unchanged(self):
        text = "[components.codex]\nhooks = true\n\n[components.antigravity]\nhooks = false\n"
        self.assertEqual(raven.migrate_gemini_section(text, self.TEMPLATE), (text, {}))

    def test_second_run_is_a_no_op(self):
        once, _ = raven.migrate_gemini_section(self._legacy(scripts=True), self.TEMPLATE)
        twice, migrated = raven.migrate_gemini_section(once, self.TEMPLATE)
        self.assertEqual(twice, once)
        self.assertEqual(migrated, {})

    def test_existing_antigravity_section_is_kept_as_written(self):
        text = self._legacy(hooks=True) + "\n[components.antigravity]\nhooks = false\n"
        updated, migrated = raven.migrate_gemini_section(text, self.TEMPLATE)
        self.assertIsNone(migrated)
        parsed = tomllib.loads(updated)
        self.assertNotIn("gemini", parsed["components"])
        self.assertEqual(parsed["components"]["antigravity"], {"hooks": False})

    def test_a_header_with_a_trailing_comment_is_migrated(self):
        text = self._legacy(hooks=True).replace(
            "[components.gemini]\n", "[components.gemini]  # turned on for agy trials\n"
        )
        updated, migrated = raven.migrate_gemini_section(text, self.TEMPLATE)
        self.assertEqual(migrated, {"hooks": True})
        self.assertNotIn("[components.gemini]", updated)
        self.assertTrue(tomllib.loads(updated)["components"]["antigravity"]["hooks"])

    def test_dotted_gemini_keys_are_left_unchanged_with_a_warning(self):
        for text in (
            "[components]\ncodex.hooks = true\ngemini.hooks = true\n\n[exclude]\npaths = []\n",
            "components.gemini.hooks = true\n\n[exclude]\npaths = []\n",
        ):
            with self.subTest(text=text):
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    updated, migrated = raven.migrate_gemini_section(text, self.TEMPLATE)
                self.assertEqual(updated, text)
                self.assertEqual(migrated, {})
                warning = stderr.getvalue()
                self.assertIn(".raven/config.toml", warning)
                self.assertIn("[components.antigravity]", warning)

    def test_the_users_own_comments_move_to_the_new_section(self):
        text = self._legacy(hooks=True).replace(
            "# old comment\n",
            "# Gemini CLI hook scripts under .gemini/hooks/raven-*.\n# ask ops before enabling\n",
        )
        updated, _ = raven.migrate_gemini_section(text, self.TEMPLATE)
        section = updated[updated.index("[components.antigravity]") : updated.index("[exclude]")]
        self.assertIn("# ask ops before enabling", section)
        self.assertNotIn(".gemini/hooks", updated)


class BuildConfigComponentTests(unittest.TestCase):
    def test_component_overrides_merge_over_defaults(self):
        config = raven.build_config(
            {"components": {"hooks": False, "unknown": True}},
            exists=True,
        )
        self.assertFalse(config.components["hooks"])
        self.assertNotIn("unknown", config.components)  # unknown key ignored

    def test_invalid_component_boolean_raises_config_error(self):
        # Issue #49 — a recognized component key with a non-bool value must
        # raise ConfigError instead of silently using the default.
        with self.assertRaises(raven.ConfigError):
            raven.build_config({"components": {"hooks": "yes"}}, exists=True)

    def test_platform_and_template_parsed(self):
        config = raven.build_config(
            {
                "template": "rust",
                "include_readme": True,
                "issue_tracker": {"platform": "github"},
                "exclude": {"paths": ["a/b", "c\\d"]},
            },
            exists=True,
        )
        self.assertEqual(config.template, "rust")
        self.assertTrue(config.include_readme)
        self.assertEqual(config.platform, "github")
        self.assertEqual(config.exclude_paths, ["a/b", "c/d"])

    def test_typo_platform_value_raises_config_error(self):
        # #173 — an unrecognized platform value (e.g. a typo like "gihtub")
        # must fail closed instead of silently coercing to a default that
        # could later drive a deletion decision.
        with self.assertRaises(raven.ConfigError):
            raven.build_config({"issue_tracker": {"platform": "gihtub"}}, exists=True)

    def test_non_string_platform_value_raises_config_error(self):
        with self.assertRaises(raven.ConfigError):
            raven.build_config({"issue_tracker": {"platform": 123}}, exists=True)

    def test_absent_issue_tracker_section_yields_unset_platform(self):
        # A config that predates `[issue_tracker]` entirely must not collapse
        # to the explicit "none" value -- see RavenConfig.platform's docstring.
        config = raven.build_config({"template": "python"}, exists=True)
        self.assertIsNone(config.platform)

    def test_issue_tracker_section_without_platform_key_yields_unset_platform(self):
        config = raven.build_config({"issue_tracker": {}}, exists=True)
        self.assertIsNone(config.platform)

    def test_include_readme_true_parses_to_bool_true(self):
        config = raven.build_config({"include_readme": True}, exists=True)
        self.assertIs(config.include_readme, True)

    def test_include_readme_false_parses_to_bool_false(self):
        config = raven.build_config({"include_readme": False}, exists=True)
        self.assertIs(config.include_readme, False)

    def test_include_readme_absent_defaults_to_false(self):
        config = raven.build_config({}, exists=True)
        self.assertIs(config.include_readme, False)

    def test_include_readme_quoted_false_string_raises_config_error(self):
        # Issue #106 — bool("false") coerces to True; a quoted TOML string
        # must not silently flip the meaning of the value.
        with self.assertRaises(raven.ConfigError):
            raven.build_config({"include_readme": "false"}, exists=True)

    def test_include_readme_quoted_true_string_raises_config_error(self):
        with self.assertRaises(raven.ConfigError):
            raven.build_config({"include_readme": "true"}, exists=True)

    def test_include_readme_numeric_raises_config_error(self):
        with self.assertRaises(raven.ConfigError):
            raven.build_config({"include_readme": 1}, exists=True)

    def test_include_readme_array_raises_config_error(self):
        with self.assertRaises(raven.ConfigError):
            raven.build_config({"include_readme": [True]}, exists=True)

    def test_include_readme_table_raises_config_error(self):
        with self.assertRaises(raven.ConfigError):
            raven.build_config({"include_readme": {"nested": True}}, exists=True)

    def test_include_readme_error_message_names_key_and_value(self):
        with self.assertRaises(raven.ConfigError) as ctx:
            raven.build_config({"include_readme": "false"}, exists=True)
        self.assertIn("include_readme", str(ctx.exception))
        self.assertIn("must be true or false", str(ctx.exception))
        self.assertIn("'false'", str(ctx.exception))

    def test_load_config_rejects_quoted_include_readme_from_toml_text(self):
        # The TOML parser turns a quoted `include_readme = "false"` into the
        # Python string "false" -- confirm the end-to-end path (parse -> build)
        # also raises, not just a synthetic dict passed directly to build_config.
        raw = raven.parse_config_toml('include_readme = "false"\n')
        self.assertEqual(raw["include_readme"], "false")
        with self.assertRaises(raven.ConfigError):
            raven.build_config(raw, exists=True)


class SourcesConfigTests(unittest.TestCase):
    """`[sources.<name>]` declarations parse into `RavenConfig.sources`.

    A dotted header arrives from `parse_config_toml` as a table nested inside
    ``sources``, so most cases go through the real parser instead of a
    hand-built dict.
    """

    def _sources(self, text):
        return raven.build_config(raven.parse_config_toml(text), exists=True).sources

    def test_no_sources_section_yields_empty_dict(self):
        self.assertEqual(raven.build_config({}, exists=False).sources, {})

    def test_declared_source_parses_with_required_defaulting_to_false(self):
        sources = self._sources('[sources.superpowers]\nkind = "claude-plugin"\n')
        self.assertEqual(sources, {"superpowers": raven.SourceSpec(kind="claude-plugin")})
        self.assertFalse(sources["superpowers"].required)

    def test_required_true_is_carried(self):
        sources = self._sources('[sources.superpowers]\nkind = "claude-plugin"\nrequired = true\n')
        self.assertTrue(sources["superpowers"].required)

    def test_two_sources_are_both_declared(self):
        sources = self._sources(
            '[sources.superpowers]\nkind = "claude-plugin"\n'
            '[sources.other]\nkind = "claude-plugin"\n'
        )
        self.assertEqual(sorted(sources), ["other", "superpowers"])

    def test_unknown_key_inside_section_is_ignored(self):
        # Forward compatibility: a field a later Raven adds must not fail an
        # older Raven's parse.
        sources = self._sources(
            '[sources.superpowers]\nkind = "claude-plugin"\nmin_version = "6.0.0"\n'
        )
        self.assertEqual(sources["superpowers"], raven.SourceSpec(kind="claude-plugin"))

    def test_missing_kind_raises_naming_the_section(self):
        with self.assertRaises(raven.ConfigError) as ctx:
            self._sources("[sources.superpowers]\nrequired = true\n")
        self.assertIn("[sources.superpowers]", str(ctx.exception))
        self.assertIn("kind", str(ctx.exception))

    def test_unrecognized_kind_raises_naming_section_and_value(self):
        with self.assertRaises(raven.ConfigError) as ctx:
            self._sources('[sources.superpowers]\nkind = "npm"\n')
        self.assertIn("[sources.superpowers]", str(ctx.exception))
        self.assertIn("claude-plugin", str(ctx.exception))
        self.assertIn("npm", str(ctx.exception))

    def test_non_bool_required_raises(self):
        with self.assertRaises(raven.ConfigError) as ctx:
            self._sources('[sources.superpowers]\nkind = "claude-plugin"\nrequired = "yes"\n')
        self.assertIn("[sources.superpowers]", str(ctx.exception))
        self.assertIn("must be true or false", str(ctx.exception))

    def test_empty_source_name_raises(self):
        with self.assertRaises(raven.ConfigError) as ctx:
            self._sources('[sources.""]\nkind = "claude-plugin"\n')
        self.assertIn("[sources.]", str(ctx.exception))

    def test_bare_sources_section_declares_nothing(self):
        self.assertEqual(self._sources("[sources]\n"), {})

    def test_key_directly_under_sources_is_rejected_as_a_source_without_a_section(self):
        with self.assertRaises(raven.ConfigError) as ctx:
            self._sources('[sources]\nkind = "claude-plugin"\n')
        self.assertIn("[sources.kind]", str(ctx.exception))

    def test_quoted_dotted_name_is_one_source(self):
        sources = self._sources('[sources."a.b"]\nkind = "claude-plugin"\n')
        self.assertEqual(sorted(sources), ["a.b"])

    def test_unquoted_dotted_name_fails_on_the_outer_source(self):
        with self.assertRaises(raven.ConfigError) as ctx:
            self._sources('[sources.a.b]\nkind = "claude-plugin"\n')
        self.assertIn("[sources.a]", str(ctx.exception))

    def test_rendered_starter_config_documents_the_section_without_declaring_one(self):
        text = raven.default_config_text("python", False, "none")
        self.assertIn("# [sources.superpowers]", text)
        self.assertIn('# kind = "claude-plugin"', text)
        self.assertIn("# required = false", text)
        # Commented out, so a fresh install declares nothing.
        self.assertEqual(raven.build_config(raven.parse_config_toml(text), exists=True).sources, {})

    def test_non_section_source_value_raises(self):
        with self.assertRaises(raven.ConfigError):
            raven.build_config({"sources": {"superpowers": "claude-plugin"}}, exists=True)

    def test_non_table_sources_value_raises(self):
        with self.assertRaises(raven.ConfigError):
            raven.build_config(raven.parse_config_toml("sources = 3\n"), exists=True)


class ParseSimpleTomlTests(unittest.TestCase):
    """Issue #28 — TOML parser must handle literal strings, quoted commas, and hash in strings."""

    def test_double_quoted_string_decoded(self):
        result = raven.parse_config_toml('template = "rust"\n')
        self.assertEqual(result["template"], "rust")

    def test_single_quoted_literal_string_decoded(self):
        result = raven.parse_config_toml("template = 'rust'\n")
        self.assertEqual(result["template"], "rust")

    def test_hash_inside_double_quoted_string_not_treated_as_comment(self):
        result = raven.parse_config_toml('key = "val#ue"\n')
        self.assertEqual(result["key"], "val#ue")

    def test_hash_inside_single_quoted_string_not_treated_as_comment(self):
        result = raven.parse_config_toml("key = 'val#ue'\n")
        self.assertEqual(result["key"], "val#ue")

    def test_array_comma_inside_quoted_string_not_split(self):
        result = raven.parse_config_toml('[exclude]\npaths = ["docs/a,b.md"]\n')
        self.assertIsInstance(result.get("exclude"), dict)
        paths = result["exclude"]["paths"]  # type: ignore[index]
        self.assertEqual(paths, ["docs/a,b.md"])

    def test_array_with_multiple_items_split_correctly(self):
        result = raven.parse_config_toml('[exclude]\npaths = ["a/b.md", "c/d.md"]\n')
        paths = result["exclude"]["paths"]  # type: ignore[index]
        self.assertEqual(paths, ["a/b.md", "c/d.md"])

    def test_hash_after_value_is_comment(self):
        result = raven.parse_config_toml('key = "value"  # this is a comment\n')
        self.assertEqual(result["key"], "value")

    def test_unterminated_double_quoted_string_raises(self):
        # Issue #49 — unterminated string must not silently become a raw scalar.
        with self.assertRaises(raven.ConfigError):
            raven.parse_config_toml('template = "python\n')

    def test_unterminated_single_quoted_string_raises(self):
        with self.assertRaises(raven.ConfigError):
            raven.parse_config_toml("template = 'python\n")

    def test_unterminated_array_raises(self):
        with self.assertRaises(raven.ConfigError):
            raven.parse_config_toml('[exclude]\npaths = ["foo"\n')

    def test_multiline_array_with_bracket_glob_in_quoted_element(self):
        # Issue #66 — a `]` inside a quoted fnmatch pattern must not terminate
        # the array continuation early.
        result = raven.parse_config_toml(
            '[exclude]\npaths = [\n  "src/[ab]*.py",\n  "docs/other.md"\n]\n'
        )
        paths = result["exclude"]["paths"]  # type: ignore[index]
        self.assertEqual(paths, ["src/[ab]*.py", "docs/other.md"])

    def test_single_line_bracket_in_quoted_value_not_misdetected_as_array(self):
        # Issue #66 — a quoted value containing `[` but no `]` must not be
        # treated as the start of a multiline array, swallowing later keys.
        result = raven.parse_config_toml('note = "see [1"\ntemplate = "python"\n')
        self.assertEqual(result["note"], "see [1")
        self.assertEqual(result["template"], "python")

    def test_dotted_header_is_a_nested_table(self):
        result = raven.parse_config_toml("[components.claude]\nhooks = false\n")
        self.assertEqual(result, {"components": {"claude": {"hooks": False}}})

    def test_escapes_in_a_double_quoted_string_are_decoded(self):
        result = raven.parse_config_toml('key = "a\\"b"\n')
        self.assertEqual(result["key"], 'a"b')

    def test_input_that_is_not_toml_is_rejected_naming_the_line(self):
        cases = {
            "bare word": 'schema = 1\ntemplate = python\n',
            "bare word in an array": '[exclude]\npaths = [docs]\n',
            "upper-case boolean": "schema = 1\ninclude_readme = TRUE\n",
            "duplicate key": 'schema = 1\nschema = 2\n',
            "section declared twice": "[exclude]\npaths = []\n[exclude]\npaths = []\n",
        }
        for name, text in cases.items():
            with self.subTest(name), self.assertRaises(raven.ConfigError) as ctx:
                raven.parse_config_toml(text)
            self.assertRegex(str(ctx.exception), r"at line [234],")


class PathWithinTests(unittest.TestCase):
    def test_matches_exact_and_descendants_only(self):
        self.assertTrue(raven.path_within(".claude/skills", ".claude/skills"))
        self.assertTrue(raven.path_within(".claude/skills/x/SKILL.md", ".claude/skills"))
        self.assertFalse(raven.path_within(".claude/skills-extra", ".claude/skills"))
        self.assertFalse(raven.path_within(".claude", ".claude/skills"))


class ReplacePlatformLineTests(unittest.TestCase):
    def test_replaces_only_active_line_in_issue_tracker_section(self):
        text = raven.default_config_text("python", False, "none")
        result = raven.replace_platform_line(text, "github")
        self.assertIn('platform = "github"', result)
        # Commented example lines like '# platform = "none"' stay untouched.
        self.assertNotIn('\nplatform = "none"', result)
        self.assertIn('# platform = "none"', result)

    def test_ignores_platform_line_outside_issue_tracker(self):
        text = 'platform = "decoy"\n\n[issue_tracker]\nplatform = "none"\n'
        result = raven.replace_platform_line(text, "gitlab")
        self.assertIn('platform = "decoy"', result)
        self.assertIn('platform = "gitlab"', result)
        self.assertNotIn('platform = "none"', result)

    def test_no_section_appends_issue_tracker_section(self):
        text = 'template = "python"\n'
        result = raven.replace_platform_line(text, "github")
        self.assertIn("[issue_tracker]", result)
        self.assertIn('platform = "github"', result)
        self.assertIn('template = "python"', result)

    def test_section_with_only_comments_inserts_active_platform_line(self):
        text = "[issue_tracker]\n# platform = \"none\"\n"
        result = raven.replace_platform_line(text, "github")
        self.assertIn('platform = "github"', result)
        self.assertIn('# platform = "none"', result)

    def test_empty_config_appends_section(self):
        result = raven.replace_platform_line("", "gitlab")
        self.assertIn("[issue_tracker]", result)
        self.assertIn('platform = "gitlab"', result)


class SyncSpellingTests(unittest.TestCase):
    def test_equivalent_header_spellings_are_not_missing(self):
        template = "[components.codex]\nx = true\n\n[edit_guard]\ny = 1\n"
        for dest in (
            "[ components.codex ]\nx = true\n[ edit_guard ]\n",
            '[components."codex"]\n["edit_guard"]\n',
            "[components]\ncodex = { x = true }\n[edit_guard]\n",
        ):
            with self.subTest(dest=dest):
                self.assertEqual(missing_config_sections(dest, template), [])
                updated, appended = append_missing_config_sections(dest, template)
                self.assertEqual((updated, appended), (dest, []))

    def test_truly_missing_section_is_still_appended(self):
        updated, appended = append_missing_config_sections(
            "[ components.codex ]\n", "[components.codex]\n\n[edit_guard]\ny = 1\n"
        )
        self.assertEqual(appended, ["[edit_guard]"])
        self.assertEqual(tomllib.loads(updated)["edit_guard"], {"y": 1})


class ConfigTests(RavenTestCase):
    def test_default_config_is_self_documenting(self):
        text = raven.default_config_text("rust", False)

        self.assertIn('template = "rust"', text)
        self.assertIn("# Language template", text)
        self.assertIn("[components.claude]", text)
        self.assertIn("[components.codex]", text)
        self.assertIn("# Codex project config", text)
        self.assertIn("tool_configs = true", text)
        self.assertIn("[exclude]", text)

    def test_default_config_includes_lifecycle_section(self):
        config = raven.default_config_text("python", False)
        self.assertIn("[lifecycle]", config)
        self.assertIn("checkpoint_enforcement = true", config)

    def test_default_config_includes_issue_tracker_section(self):
        config = raven.default_config_text("python", False)
        self.assertIn("[issue_tracker]", config)
        self.assertIn('platform = "none"', config)

    def test_default_config_embeds_github_platform(self):
        config = raven.default_config_text("python", False, "github")
        self.assertIn('platform = "github"', config)
        # The comment block contains "# platform = "none""; check the active (uncommented) line.
        self.assertNotIn('\nplatform = "none"', config)

    def test_default_config_embeds_gitlab_platform(self):
        config = raven.default_config_text("python", False, "gitlab")
        self.assertIn('platform = "gitlab"', config)

    def test_update_config_platform_replaces_platform_value(self):
        config_path = self.destination / ".raven" / "config.toml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(raven.default_config_text("python", False, "none"), encoding="utf-8")

        raven._update_config_platform(config_path, "github")

        text = config_path.read_text(encoding="utf-8")
        self.assertIn('platform = "github"', text)
        self.assertNotIn('\nplatform = "none"', text)

    def test_init_with_platform_writes_platform_to_config(self):
        import argparse

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            rc = raven.cmd_init(
                argparse.Namespace(
                    destination=str(self.destination), language="python", platform="github"
                )
            )
        self.assertEqual(rc, 0)
        text = (self.destination / ".raven" / "config.toml").read_text(encoding="utf-8")
        self.assertIn('platform = "github"', text)

    def test_install_platform_flag_updates_existing_config(self):
        import argparse

        (self.destination / ".raven").mkdir(parents=True, exist_ok=True)
        config_path = self.destination / ".raven" / "config.toml"
        config_path.write_text(raven.default_config_text("python", False, "none"), encoding="utf-8")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            rc = raven.cmd_install(
                argparse.Namespace(
                    destination=str(self.destination),
                    language=None,
                    args=None,
                    overrides=[],
                    dry_run=False,
                    include_readme=False,
                    adopt=[],
                    platform="github",
                )
            )
        self.assertEqual(rc, 0)
        self.assertIn('platform = "github"', config_path.read_text(encoding="utf-8"))


class PlatformGatingTests(RavenTestCase):
    """Issue-tracker skills are gated by the platform field in config."""

    def _make_config(self, platform: str) -> raven.RavenConfig:
        config_path = self.destination / ".raven" / "config.toml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(
            raven.default_config_text("python", False, platform), encoding="utf-8"
        )
        return raven.load_config(self.destination)

    def _skill_entries(self, platform: str) -> set[str]:
        config = self._make_config(platform)
        template = REPO_ROOT / "python"
        entries = raven.iter_template_entries(template, self.excludes, config)
        return {e.relative for e in entries}

    def test_load_config_parses_platform_github(self):
        config = self._make_config("github")
        self.assertEqual(config.platform, "github")

    def test_load_config_parses_platform_gitlab(self):
        config = self._make_config("gitlab")
        self.assertEqual(config.platform, "gitlab")

    def test_load_config_parses_platform_none(self):
        config = self._make_config("none")
        # Explicit "none" is a real value, distinct from unset (None) -- see
        # test_load_config_default_platform_is_unset below (#173).
        self.assertEqual(config.platform, "none")
        self.assertIsNotNone(config.platform)

    def test_load_config_default_platform_is_unset(self):
        # No config file present at all -- platform must come back unset
        # (None), not collapse to the explicit string "none" (#173). This
        # test's name and assertion previously pinned the collapse this issue
        # fixes; renamed from test_load_config_default_platform_is_none.
        config = raven.load_config(self.destination)
        self.assertIsNone(config.platform)

    def test_load_config_predating_issue_tracker_section_yields_unset_platform(self):
        # #173 regression: an install whose config predates `[issue_tracker]`
        # gating entirely (no section at all) must not lose platform-gated
        # skills on upgrade -- the root cause was this collapsing to "none",
        # which platform_excluded treats as "exclude every gated skill".
        config_path = self.destination / ".raven" / "config.toml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text('template = "python"\ninclude_readme = false\n', encoding="utf-8")
        config = raven.load_config(self.destination)
        self.assertIsNone(config.platform)

    def test_load_config_raises_on_typo_platform_value(self):
        # #173 regression: a hand-edited or corrupted config with an
        # unrecognized platform value (e.g. "gihtub") must raise ConfigError
        # when loaded, so callers route it through the abort path instead of
        # ever reaching a deletion decision.
        config_path = self.destination / ".raven" / "config.toml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(
            raven.default_config_text("python", False, "gihtub"), encoding="utf-8"
        )
        with self.assertRaises(raven.ConfigError):
            raven.load_config(self.destination)

    def test_platform_excluded_treats_unset_like_explicit_none(self):
        # platform_excluded is the install-time gate and must keep its
        # current effective behavior for unset config: exclude both
        # issue-tracker skills, same as explicit platform="none" (#173).
        config_unset = raven.RavenConfig(
            template="python",
            include_readme=False,
            components={},
            claude_components={},
            codex_components={},
            exclude_paths=[],
            platform=None,
        )
        self.assertTrue(
            raven.platform_excluded(".agents/skills/raven-github-issues/SKILL.md", config_unset)
        )
        self.assertTrue(
            raven.platform_excluded(".agents/skills/raven-gitlab-issues/SKILL.md", config_unset)
        )

    def test_load_config_raises_on_unreadable_file(self):
        # An unreadable config is a damaged install: fail closed with ConfigError
        # rather than returning a healthy-looking default (#47).
        config_path = self.destination / ".raven" / "config.toml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_bytes(b"\xff\xfe not valid utf-8")

        with self.assertRaises(raven.ConfigError):
            raven.load_config(self.destination)

    def test_github_platform_includes_github_skill(self):
        entries = self._skill_entries("github")
        self.assertTrue(
            any("raven-github-issues" in e for e in entries),
            f"raven-github-issues not found in entries: {sorted(entries)[:10]}",
        )

    def test_github_platform_excludes_gitlab_skill(self):
        entries = self._skill_entries("github")
        self.assertFalse(
            any("raven-gitlab-issues" in e for e in entries),
            "raven-gitlab-issues should be excluded when platform=github",
        )

    def test_gitlab_platform_includes_gitlab_skill(self):
        entries = self._skill_entries("gitlab")
        self.assertTrue(
            any("raven-gitlab-issues" in e for e in entries),
            f"raven-gitlab-issues not found in entries: {sorted(entries)[:10]}",
        )

    def test_gitlab_platform_excludes_github_skill(self):
        entries = self._skill_entries("gitlab")
        self.assertFalse(
            any("raven-github-issues" in e for e in entries),
            "raven-github-issues should be excluded when platform=gitlab",
        )

    def test_none_platform_excludes_both_issue_skills(self):
        entries = self._skill_entries("none")
        self.assertFalse(
            any("raven-github-issues" in e for e in entries),
            "raven-github-issues should be excluded when platform=none",
        )
        self.assertFalse(
            any("raven-gitlab-issues" in e for e in entries),
            "raven-gitlab-issues should be excluded when platform=none",
        )

    def test_triage_discovery_skill_installs_at_every_platform(self):
        # Deliberately absent from PLATFORM_GATED_SKILLS: FOLD IN, DROP, and the
        # sub-agent reporting contract are all tracker-independent, so the skill
        # must ship even where no issue tracker is configured.
        for platform in ("github", "gitlab", "none"):
            with self.subTest(platform=platform):
                entries = self._skill_entries(platform)
                self.assertTrue(
                    any("raven-triage-discovery" in e for e in entries),
                    f"raven-triage-discovery should install at platform={platform}",
                )

    def test_platform_excluded_helper_directly(self):
        config_github = self._make_config("github")
        config_gitlab = self._make_config("gitlab")
        config_none = self._make_config("none")

        # github skill gating
        self.assertFalse(
            raven.platform_excluded(".agents/skills/raven-github-issues/SKILL.md", config_github)
        )
        self.assertTrue(
            raven.platform_excluded(".agents/skills/raven-github-issues/SKILL.md", config_gitlab)
        )
        self.assertTrue(
            raven.platform_excluded(".agents/skills/raven-github-issues/SKILL.md", config_none)
        )

        # gitlab skill gating
        self.assertTrue(
            raven.platform_excluded(".agents/skills/raven-gitlab-issues/SKILL.md", config_github)
        )
        self.assertFalse(
            raven.platform_excluded(".agents/skills/raven-gitlab-issues/SKILL.md", config_gitlab)
        )
        self.assertTrue(
            raven.platform_excluded(".agents/skills/raven-gitlab-issues/SKILL.md", config_none)
        )

        # unrelated skills are never excluded by platform
        self.assertFalse(
            raven.platform_excluded(".agents/skills/raven-commit/SKILL.md", config_none)
        )


class TemplateGatingTests(RavenTestCase):
    """The raven-dotfiles skill is gated to template=dotfiles."""

    def _make_config(self, template: str) -> raven.RavenConfig:
        config_path = self.destination / ".raven" / "config.toml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(raven.default_config_text(template, False), encoding="utf-8")
        return raven.load_config(self.destination)

    def _skill_entries(self, template: str) -> set[str]:
        config = self._make_config(template)
        template_dir = REPO_ROOT / template
        entries = raven.iter_template_entries(template_dir, self.excludes, config)
        return {e.relative for e in entries}

    def test_dotfiles_template_includes_dotfiles_skill(self):
        entries = self._skill_entries("dotfiles")
        self.assertTrue(
            any("raven-dotfiles" in e for e in entries),
            f"raven-dotfiles not found in entries: {sorted(entries)[:10]}",
        )

    def test_generic_template_excludes_dotfiles_skill(self):
        # #224 -- generic is dotfiles' shape without its domain content. The
        # template gate is what keeps the two apart at install time.
        entries = self._skill_entries("generic")
        self.assertFalse(
            any("raven-dotfiles" in e for e in entries),
            "raven-dotfiles should be excluded when template=generic",
        )

    def test_python_template_excludes_dotfiles_skill(self):
        entries = self._skill_entries("python")
        self.assertFalse(
            any("raven-dotfiles" in e for e in entries),
            "raven-dotfiles should be excluded when template=python",
        )

    def test_template_excluded_helper_directly(self):
        config_dotfiles = self._make_config("dotfiles")
        config_python = self._make_config("python")

        self.assertFalse(
            raven.template_excluded(".agents/skills/raven-dotfiles/SKILL.md", config_dotfiles)
        )
        self.assertTrue(
            raven.template_excluded(".agents/skills/raven-dotfiles/SKILL.md", config_python)
        )
        # .claude/skills twin is also gated
        self.assertTrue(
            raven.template_excluded(".claude/skills/raven-dotfiles/SKILL.md", config_python)
        )
        # unrelated skills are never excluded by template
        self.assertFalse(
            raven.template_excluded(".agents/skills/raven-commit/SKILL.md", config_python)
        )

    def test_template_excluded_when_template_is_none(self):
        config_no_template = raven.build_config({}, exists=False)
        self.assertTrue(
            raven.template_excluded(".agents/skills/raven-dotfiles/SKILL.md", config_no_template)
        )


class PlatformDryRunTests(RavenTestCase):
    """Fresh-install dry runs must preview --platform gating without writing config."""

    def _install_args(self, dry_run: bool) -> argparse.Namespace:
        return argparse.Namespace(
            destination=str(self.destination),
            args=["python"],
            language=None,
            overrides=[],
            dry_run=dry_run,
            include_readme=False,
            adopt=[],
            platform="github",
        )

    def test_fresh_install_dry_run_previews_platform_gating(self):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            rc = raven.cmd_install(self._install_args(dry_run=True))

        self.assertEqual(rc, 0)
        output = buffer.getvalue()
        self.assertIn("raven-github-issues", output)
        self.assertNotIn("raven-gitlab-issues", output)

    def test_fresh_install_dry_run_writes_no_config(self):
        with contextlib.redirect_stdout(io.StringIO()):
            raven.cmd_install(self._install_args(dry_run=True))

        self.assertFalse((self.destination / ".raven" / "config.toml").exists())

    def test_existing_config_dry_run_does_not_persist_platform(self):
        config_path = self.destination / ".raven" / "config.toml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(
            raven.default_config_text("python", False, "gitlab"), encoding="utf-8"
        )
        before = config_path.read_text(encoding="utf-8")

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            rc = raven.cmd_install(self._install_args(dry_run=True))

        self.assertEqual(rc, 0)
        self.assertEqual(config_path.read_text(encoding="utf-8"), before)
        output = buffer.getvalue()
        self.assertIn("raven-github-issues", output)
        self.assertNotIn("raven-gitlab-issues", output)


class ComponentSetCoverageTests(unittest.TestCase):
    """Every component map Raven defines must be documented by the starter config.

    A per-agent section was once absent from config.toml.tmpl for a whole release
    (#262) while its defaults already existed, so a repo
    regenerating its config still could not discover the adapter -- and nothing
    failed. Driven off the constants rather than a literal key list, so a new
    component map, or a new key in an existing one, fails here until the
    template documents it.
    """

    # (starter-config section, RavenConfig field, shipped defaults).
    COMPONENT_SETS = (
        ("components", "components", raven.DEFAULT_COMPONENTS),
        ("components.claude", "claude_components", raven.DEFAULT_CLAUDE_COMPONENTS),
        ("components.codex", "codex_components", raven.DEFAULT_CODEX_COMPONENTS),
        (
            "components.antigravity",
            "antigravity_components",
            raven.DEFAULT_ANTIGRAVITY_COMPONENTS,
        ),
    )

    @staticmethod
    def _declared_keys(text):
        """Section name -> keys it actually assigns, ignoring commented-out examples.

        A plain substring search cannot tell `[components.antigravity]` from the
        commented `# [sources.superpowers]` example, and cannot tell which
        section a `hooks = true` line belongs to -- `hooks` is a key in three
        of these maps.
        """
        sections: dict[str, set[str]] = {}
        current = None
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.startswith("[") and stripped.endswith("]"):
                current = stripped[1:-1]
                sections.setdefault(current, set())
                continue
            if current is None or "=" not in stripped:
                continue
            sections[current].add(stripped.partition("=")[0].strip())
        return sections

    def test_starter_config_declares_every_component_section(self):
        declared = self._declared_keys(raven.default_config_text("python", False))
        for section, _field, _defaults in self.COMPONENT_SETS:
            with self.subTest(section=section):
                self.assertIn(section, declared)

    def test_starter_config_declares_every_component_key(self):
        declared = self._declared_keys(raven.default_config_text("python", False))
        for section, _field, defaults in self.COMPONENT_SETS:
            with self.subTest(section=section):
                # Exact, both ways: an undocumented component is undiscoverable,
                # and a documented key Raven no longer reads is an inert switch.
                self.assertEqual(declared.get(section, set()), set(defaults))

    def test_starter_config_values_round_trip_to_the_shipped_defaults(self):
        # The file must state what Raven actually does: a flipped literal in
        # the template would silently change every fresh install's behavior
        # while `build_config` still reported the untouched defaults.
        raw = raven.parse_config_toml(raven.default_config_text("python", False))
        config = raven.build_config(raw, exists=True)
        for section, field, defaults in self.COMPONENT_SETS:
            with self.subTest(section=section):
                self.assertEqual(getattr(config, field), defaults)


class HasGeminiSectionTests(RavenTestCase):
    """`has_gemini_section` reads the parsed table, so every TOML spelling counts (#472)."""

    def setUp(self):
        super().setUp()
        self.config_path = self.destination / ".raven" / "config.toml"
        self.config_path.parent.mkdir(parents=True)

    def _has(self, text):
        self.config_path.write_text(text, encoding="utf-8")
        return has_gemini_section(self.destination)

    def test_dotted_key_under_components_is_detected(self):
        self.assertTrue(self._has("[components]\ngemini.hooks = true\n"))

    def test_root_dotted_key_is_detected(self):
        self.assertTrue(self._has("components.gemini.hooks = true\n"))

    def test_header_spellings_are_detected(self):
        for header in (
            "[components.gemini]",
            "[ components.gemini ]",
            '["components".gemini]',
            '[components."gemini"]',
            "[components . 'gemini']",
        ):
            with self.subTest(header=header):
                self.assertTrue(self._has(f"{header}\nhooks = true\n"))

    def test_absent_table_is_not_detected(self):
        self.assertFalse(self._has("[components.antigravity]\nhooks = true\n"))

    def test_unparseable_config_is_not_detected(self):
        self.assertFalse(self._has('[components.gemini]\nhooks = "unclosed\n'))

    def test_dotted_key_config_is_left_unchanged_with_a_warning(self):
        text = "[components]\ncodex.hooks = true\ngemini.hooks = true\n\n[exclude]\npaths = []\n"
        self.config_path.write_text(text, encoding="utf-8")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            result = migrate_gemini_config(self.destination, "python")
        self.assertIsNone(result)
        self.assertEqual(self.config_path.read_text(encoding="utf-8"), text)
        self.assertIn("dotted form", stderr.getvalue())


class NonUtf8ConfigTests(RavenTestCase):
    """A config Raven must parse but cannot decode fails cleanly (#447)."""

    def setUp(self):
        super().setUp()
        self.config_path = self.destination / ".raven" / "config.toml"
        self.config_path.parent.mkdir(parents=True)
        self.config_path.write_bytes(b'template = "python"\n# caf\xe9\n')

    def _run(self, *args):
        return subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts" / "raven.py"),
                "-d",
                str(self.destination),
                *args,
            ],
            capture_output=True,
            text=True,
        )

    def test_install_and_upgrade_exit_two_naming_the_file(self):
        for command in ("install", "upgrade"):
            with self.subTest(command=command):
                result = self._run(command)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("config.toml could not be read", result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_doctor_reports_a_finding_without_traceback(self):
        result = self._run("doctor")
        self.assertNotIn("Traceback", result.stdout + result.stderr)
        self.assertIn("config.toml could not be read", result.stdout)
        self.assertNotEqual(result.returncode, 0)

    def test_config_editors_raise_config_error(self):
        editors = (
            lambda: sync_config_sections(self.destination, "python"),
            lambda: migrate_gemini_config(self.destination, "python"),
            lambda: update_config_optional_mcp(self.config_path, []),
            lambda: raven._update_config_platform(self.config_path, "github"),
        )
        for edit in editors:
            with self.assertRaises(raven.ConfigError):
                edit()
        self.assertEqual(self.config_path.read_bytes(), b'template = "python"\n# caf\xe9\n')

    def test_has_gemini_section_tolerates_undecodable_bytes(self):
        self.assertFalse(has_gemini_section(self.destination))


if __name__ == "__main__":
    unittest.main()
