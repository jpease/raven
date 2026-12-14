import importlib.util
import re
import unittest

from helpers import REPO_ROOT

FRONTMATTER_RE = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)


def _agy_mcp_write_tools():
    """The agy hook's ``MCP_WRITE_TOOLS``: one list for both adapters' MCP write set."""
    path = REPO_ROOT / "common" / ".agents" / "hooks" / "raven-agy-hook.py"
    spec = importlib.util.spec_from_file_location("raven_agy_hook", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.MCP_WRITE_TOOLS


# The full read-only guarantee: every write/rename-capable operation an
# agent could otherwise reach, including the LSP/GitNexus MCP write paths
# that the agy hook denies to agy subagents.
REQUIRED_DISALLOWED_TOOLS = {"Write", "Edit", "NotebookEdit"} | {
    f"mcp__{server}__{tool}" for server, tool in _agy_mcp_write_tools()
}

READ_ONLY_AGENTS = ("raven-code-reviewer", "raven-codebase-cartographer", "raven-refactor-reviewer")

AGY_AGENTS_DIR = REPO_ROOT / "common" / ".agents" / "agents"

# agy tool names, from the agy 1.5.30 `agy-customizations` builtin skill's
# subagent-conversion guidance. agy has no denylist field, and an agent with no
# `tools:` list gets only a small read-only default, so each one pins its set.
_AGY_SHELL_TOOLS = ("read_file", "run_command", "manage_task")
EXPECTED_AGY_TOOLS = {
    "raven-prose-reviewer": ("read_file",),
    "raven-security-reviewer": _AGY_SHELL_TOOLS,
    "raven-test-debugger": _AGY_SHELL_TOOLS,
    "raven-code-reviewer": _AGY_SHELL_TOOLS,
    "raven-codebase-cartographer": _AGY_SHELL_TOOLS,
    "raven-refactor-reviewer": _AGY_SHELL_TOOLS,
}
FORBIDDEN_AGY_TOOLS = {"edit_file", "write_file"}


def frontmatter_fields(path):
    """Return the agent frontmatter as a dict, parsed without a YAML dependency.

    Values are read as raw comma-separated strings where relevant (``tools``,
    ``disallowedTools``) rather than through a full YAML parser, since agent
    frontmatter is a flat key: value block.
    """
    text = path.read_text(encoding="utf-8")
    match = FRONTMATTER_RE.match(text)
    assert match, f"expected {path} to start with a --- frontmatter block"
    fields = {}
    for line in match.group(1).splitlines():
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip()
    return fields


class ReadOnlyAgentDisallowedToolsTests(unittest.TestCase):
    """raven-code-reviewer, raven-codebase-cartographer, and raven-refactor-reviewer
    must use a disallowedTools denylist, not a tools: allowlist. These agent prompts
    instruct the agent to use LSP and GitNexus; a tools: allowlist
    silently drops whichever of those the list omits, so the agent is told
    to call tools it cannot reach with no error surfaced (#143).
    """

    def _fields(self, agent_name):
        return frontmatter_fields(REPO_ROOT / "common" / ".claude" / "agents" / f"{agent_name}.md")

    def test_no_tools_allowlist(self):
        for agent_name in READ_ONLY_AGENTS:
            with self.subTest(agent=agent_name):
                self.assertNotIn(
                    "tools",
                    self._fields(agent_name),
                    f"{agent_name} must not carry a tools: allowlist -- it would drop "
                    "MCP servers (LSP, GitNexus) the agent prompt depends on",
                )

    def test_disallowed_tools_covers_every_write_and_rename_operation(self):
        for agent_name in READ_ONLY_AGENTS:
            with self.subTest(agent=agent_name):
                fields = self._fields(agent_name)
                self.assertIn("disallowedTools", fields)
                disallowed = {tool.strip() for tool in fields["disallowedTools"].split(",")}
                missing = REQUIRED_DISALLOWED_TOOLS - disallowed
                self.assertFalse(
                    missing,
                    f"{agent_name} disallowedTools is missing {sorted(missing)!r} -- "
                    "the read-only guarantee is incomplete",
                )

    def test_agy_hook_denies_every_mcp_tool_the_claude_agents_disallow(self):
        # agy has no denylist field, so the agy hook's MCP_WRITE_TOOLS is the
        # agy half of this guarantee. An MCP tool added to disallowedTools alone
        # would stay open to agy subagents.
        for agent_name in READ_ONLY_AGENTS:
            with self.subTest(agent=agent_name):
                disallowed = {
                    tool.strip() for tool in self._fields(agent_name)["disallowedTools"].split(",")
                }
                mcp = {tool for tool in disallowed if tool.startswith("mcp__")}
                self.assertEqual(mcp - REQUIRED_DISALLOWED_TOOLS, set())


def agy_tools(path):
    raw = frontmatter_fields(path)["tools"]
    match = re.fullmatch(r"\[(.*)\]", raw)
    assert match, f"expected a flow-style tools list in {path}, got {raw!r}"
    return [entry.strip() for entry in match.group(1).split(",")]


class AntigravityAgentFrontmatterTests(unittest.TestCase):
    """Each `.agents/agents/` file is an agy subagent with a pinned, write-free tool list."""

    def _paths(self):
        return sorted(AGY_AGENTS_DIR.glob("raven-*.md"))

    def test_every_agent_is_pinned(self):
        self.assertEqual({path.stem for path in self._paths()}, set(EXPECTED_AGY_TOOLS))

    def test_tools_match_expected_allowlist(self):
        for path in self._paths():
            with self.subTest(agent=path.stem):
                self.assertEqual(agy_tools(path), list(EXPECTED_AGY_TOOLS[path.stem]))

    def test_no_write_tool(self):
        for path in self._paths():
            with self.subTest(agent=path.stem):
                self.assertFalse(set(agy_tools(path)) & FORBIDDEN_AGY_TOOLS)

    def test_each_is_a_subagent_only(self):
        for path in self._paths():
            with self.subTest(agent=path.stem):
                fields = frontmatter_fields(path)
                self.assertEqual(fields["name"], path.stem)
                self.assertEqual((fields["subagent"], fields["mainAgent"]), ("true", "false"))

    def test_mcp_using_agents_inherit_mcp(self):
        for agent_name in READ_ONLY_AGENTS:
            with self.subTest(agent=agent_name):
                fields = frontmatter_fields(AGY_AGENTS_DIR / f"{agent_name}.md")
                self.assertEqual(fields.get("inheritMcp"), "true")


CODEX_AGENTS_DIR = REPO_ROOT / "common" / ".codex" / "agents"
IGNORED_CODEX_ROLE_KEYS = ("sandbox_mode", "approval_policy", "model_provider")
CODEX_SUBAGENT_DOCS = "https://developers.openai.com/codex/subagents"


class CodexAgentRoleKeysTests(unittest.TestCase):
    def _paths(self):
        paths = sorted(CODEX_AGENTS_DIR.glob("raven-*.toml"))
        self.assertTrue(paths)
        return paths

    def test_no_agent_sets_a_key_codex_ignores(self):
        for path in self._paths():
            lines = path.read_text(encoding="utf-8").splitlines()
            with self.subTest(agent=path.stem):
                for key in IGNORED_CODEX_ROLE_KEYS:
                    pattern = re.compile(rf"^\s*{key}\s*=")
                    self.assertFalse(
                        any(pattern.match(line) for line in lines),
                        f"{path.name} sets {key}, which Codex ignores in custom agents: {CODEX_SUBAGENT_DOCS}",
                    )
                self.assertFalse(
                    any(re.match(r"^\s*\[mcp_servers", line) for line in lines),
                    f"{path.name} sets mcp_servers, which Codex ignores in custom agents: {CODEX_SUBAGENT_DOCS}",
                )

    def test_only_prose_reviewer_disables_shell(self):
        for path in self._paths():
            lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines()]
            disabled = "shell_tool = false" in lines
            with self.subTest(agent=path.stem):
                if path.stem == "raven-prose-reviewer":
                    self.assertIn("[features]", lines)
                    self.assertEqual(lines[lines.index("[features]") + 1], "shell_tool = false")
                else:
                    self.assertFalse(disabled)


if __name__ == "__main__":
    unittest.main()
