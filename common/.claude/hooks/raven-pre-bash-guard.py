#!/usr/bin/env python3
"""PreToolUse hook: deny destructive bash commands (rm -rf /, git reset --hard, dropdb, ...)
and commands that print a secret-bearing file (cat .env), and ask before one that
publishes or deletes something remote (npm publish, gh repo delete).

Every rule reasons about a tokenized command rather than its raw text: the
program is resolved past wrappers and environment assignments, options are
normalized so `-rf`, `-fr` and `--recursive --force` are one intent, payloads
handed to a nested interpreter are followed, and heredoc bodies that are data
rather than code are dropped.

Matching raw text instead is both noisier and leakier. It fires on any mention
-- a search pattern, a commit message, a line of documentation -- while missing
the ordinary spellings that put an option between a verb and its object, so
`kubectl -n default delete deployment` reads as harmless. Claude Code documents
the same fragility for its own Bash permission patterns.
"""

from __future__ import annotations

import glob
import importlib.util
import itertools
import json
import os
import re
import shlex
import sys
from collections.abc import Callable, Iterator
from contextlib import suppress
from importlib.machinery import SourceFileLoader
from pathlib import Path
from typing import NamedTuple

# Tokens made up solely of these characters are top-level shell operators that
# separate one simple command from the next.
_OPERATOR_CHARS = frozenset(";|&()<>")

# Long options that map onto the short letters the destructive rules reason about.
# One shared map is enough: the program check gates which rule consumes the flags.
# `--force-with-lease` is deliberately absent: it is a *different* intent from
# `--force` (it refuses to overwrite work it has not seen), and it must not fold
# into the same `f` that denies a plain force-push -- see `_is_destructive_git`.
_LONG_OPTION_LETTERS = {
    "--recursive": "r",
    "--force": "f",
    "--delete": "d",
}

# Programs whose heredoc body is *executed* rather than consumed as data. A body
# fed to one of these is shell code and must still be scanned; a body fed to
# anything else (python3, jq, cat, a REST client) is stdin data that never runs
# as a command. Determining which decides whether `_strip_heredoc_bodies` may
# drop it, so an unrecognized program is treated as a shell -- err toward
# scanning.
_SHELL_PROGRAMS = frozenset({"sh", "bash", "dash", "ksh", "zsh", "csh", "tcsh", "fish"})

# Programs that retrieve a URL. What they emit is remote content, which
# AGENTS.md Safety Rules treat as untrusted; piping it into an
# interpreter is the step that turns that content into execution.
_FETCH_PROGRAMS = frozenset({"curl", "wget", "http", "https", "httpie", "aria2c"})

# Interpreters that execute *stdin* when handed no script operand, so
# `<fetcher> | <interpreter>` runs whatever the URL served. The shells are the
# common spelling; the rest are in scope because `curl ... | python3 -` has the
# identical consequence and costs one entry to cover.
_STDIN_INTERPRETERS = _SHELL_PROGRAMS | frozenset({"python", "python3", "node", "ruby", "perl"})

# `<<WORD`, `<<-WORD`, `<<'WORD'`, `<<"WORD"`. The negative lookahead excludes
# `<<<`, which is a herestring: its operand is on the same line, with no body.
_HEREDOC_INTRODUCER = re.compile(
    r"<<(?!<)-?[ \t]*(?:'([^']*)'|\"([^\"]*)\"|([A-Za-z_][A-Za-z0-9_]*))"
)


def _load_payload() -> dict | None:
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        return None
    # Valid JSON of the wrong shape (a list, a bare string, a number) is still
    # unusable: returning it would break the `dict` contract below and raise on
    # `.get`. That is the one parseable input that would traceback instead of
    # failing open, on every tool call.
    return payload if isinstance(payload, dict) else None


def _extract_command(payload: dict) -> str:
    tool_input = payload.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        tool_input = {}
    return tool_input.get("command") or payload.get("command") or ""


def _is_codex_hook(payload: dict) -> bool:
    # Both Claude Code and Codex include these fields; both use the structured JSON path.
    return "hook_event_name" in payload or "tool_name" in payload


def _deny(message: str, payload: dict) -> int:
    if _is_codex_hook(payload):
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": message,
                    }
                }
            )
        )
        return 0
    print(message, file=sys.stderr)
    return 2


def _deny_message(command: str) -> str:
    return (
        "Blocked potentially destructive command."
        f" Ask for explicit approval before running: {command}"
    )


def _comment_start(line: str) -> int | None:
    """Where a comment begins on `line`, or None.

    `#` opens one only at the start of an unquoted word. `shlex` also accepts it
    inside a word, which would hide the rest of `git checkout fix#5 && ...`.
    """
    quote = ""
    escaped = False
    word_start = True
    for index, ch in enumerate(line):
        if escaped:
            escaped = word_start = False
        elif ch == "\\" and quote != "'":
            escaped = True
        elif quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
            word_start = False
        elif ch == "#" and word_start:
            return index
        else:
            word_start = ch.isspace() or ch in _OPERATOR_CHARS
    return None


def _logical_line(lines: list[str], index: int) -> tuple[str, int]:
    """The line at `index` joined with the lines its trailing backslash continues onto.

    Returns the joined text and the index after it. An even number of
    backslashes is escaped text, and a comment never continues.
    """
    line = lines[index]
    index += 1
    while (
        index < len(lines)
        and (len(line) - len(line.rstrip("\\"))) % 2
        and _comment_start(line) is None
    ):
        line = line[:-1] + lines[index]
        index += 1
    return line, index


def _joined(lines: list[str]) -> list[str]:
    """`lines` with every continued line joined."""
    joined: list[str] = []
    index = 0
    while index < len(lines):
        line, index = _logical_line(lines, index)
        joined.append(line)
    return joined


class _Scope:
    """One level of parentheses: a subshell, or a substitution inside `host`'s arguments.

    `directory` is where its commands run, relative to where the scan started.
    A `cd` changes it for this level only, so it is filled in while scanning.
    """

    def __init__(self, parent: _Scope | None = None, host: list[str] | None = None) -> None:
        self.parent = parent
        self.host = host
        self.directory: str | None = None


class _Segment(NamedTuple):
    """A simple command. See `_segments`."""

    tokens: list[str]
    #: Whether it reads stdin from its own `<` or `<<` redirect.
    own_stdin: bool
    #: The file a `<` redirect names.
    stdin_file: str | None
    scope: _Scope


def _command_segments(command: str) -> list[list[str]]:
    """The tokens of each simple command in `command`; see `_segments`."""
    return [segment.tokens for segment in _segments(command)]


def _segments(command: str) -> list[_Segment]:
    """Split a command into simple-command segments of tokens.

    Each segment records whether its command reads stdin from its own `<` or
    `<<` redirect, in which case nothing piped to it is read. A redirect from a
    process substitution, `< <(...)`, does not count: that is another command's
    output.

    Splits on top-level shell operators (``;`` ``|`` ``&`` ``(`` ``)`` ``<``
    ``>`` and newlines) while respecting quotes. On a lexer error such as
    unbalanced quotes, that line falls back to a whitespace split so the
    remaining checks still run (best effort -- err toward more checking).
    """
    segments: list[_Segment] = []
    scope = _Scope()
    for line in command.splitlines():
        try:
            lexer = shlex.shlex(line[: _comment_start(line)], posix=True, punctuation_chars=True)
            lexer.whitespace_split = True
            lexer.commenters = ""
            tokens = list(lexer)
        except ValueError:
            segments.append(_Segment(line.split(), False, None, scope))
            continue

        # A redirect ends a segment without ending its command, so `owner`
        # stays on the segment holding the command's name.
        parts: list[list[str]] = [[]]
        scopes = [scope]
        own_stdin: set[int] = set()
        stdin_parts: dict[int, int] = {}
        owner = 0
        for token in tokens:
            if not (token and all(ch in _OPERATOR_CHARS for ch in token)):
                parts[-1].append(token)
                continue
            for ch in token:
                if ch == "(":
                    substitutes = parts[-1] and parts[-1][-1].endswith("$")
                    scope = _Scope(scope, parts[-1] if substitutes else None)
                elif ch == ")":
                    scope = scope.parent or scope
            parts.append([])
            scopes.append(scope)
            if token in {"<", "<<"}:
                own_stdin.add(owner)
                if token == "<":
                    stdin_parts[owner] = len(parts) - 1
            elif token.startswith("<("):
                own_stdin.discard(owner)
            if not set(token) <= {"<", ">"} and token not in {">&", "<&", "&>", "&>>", ">|"}:
                owner = len(parts) - 1
        for index, part in enumerate(parts):
            stdin = parts[stdin_parts[index]] if index in stdin_parts else []
            segments.append(
                _Segment(part, index in own_stdin, stdin[0] if stdin else None, scopes[index])
            )

    return [segment for segment in segments if segment.tokens]


def _line_program(line: str) -> str | None:
    """The program a single command line invokes, or None if it cannot be read."""
    for segment in _command_segments(line):
        parsed = _program_and_args(segment)
        if parsed is not None:
            return parsed[0].rsplit("/", 1)[-1].lower()
    return None


def _heredoc_body_may_run(line: str) -> bool:
    """Whether a heredoc introduced on `line` can reach a shell that executes it.

    True when the line's first program is a shell or cannot be read, and when
    any later command on it is a shell reading stdin: `cd x && bash <<EOF` and
    `cat <<EOF | bash` both run the body.
    """
    program = _line_program(line)
    if program is None or program in _SHELL_PROGRAMS:
        return True
    for segment in _command_segments(line):
        parsed = _program_and_args(segment)
        if parsed is None:
            continue
        name = parsed[0].rsplit("/", 1)[-1].lower()
        if name in _SHELL_PROGRAMS and _is_bare_interpreter(name, parsed[1]):
            return True
    return False


def _strip_heredoc_bodies(command: str, join: bool = False) -> str:
    """Drop heredoc bodies that are data rather than code, keeping their introducer lines.

    With `join`, lines continued by a trailing backslash are joined, except in
    a dropped body. That happens here because a body starts after the whole
    continued line, and its own last line must not swallow the delimiter.

    A heredoc body is the stdin of the program on its introducer line. When that
    program is not a shell -- `python3 - <<'PY'`, `jq -f - <<EOF`, `gh pr create
    --body-file - <<EOF` -- the body never executes, so scanning it can only
    produce false positives. And they are not hypothetical: review prose, commit
    messages, SQL and documentation routinely *name* destructive commands, and
    the raw-text family matches text rather than intent. Blocking those trains
    people to route around the guard by writing the same content to a file and
    running that instead, which defeats it entirely while making the result less
    reviewable.

    A body fed to a shell (`bash <<EOF`) *is* code and is kept. So is a body
    whose introducer line this cannot parse, and any text after an unterminated
    delimiter -- both err toward scanning.

    The introducer line itself is always kept: it is a real command.
    """
    lines = command.splitlines()
    kept: list[str] = []
    index = 0
    while index < len(lines):
        line, index = _logical_line(lines, index) if join else (lines[index], index + 1)
        kept.append(line)

        delimiters = [
            quoted_single or quoted_double or bare
            for quoted_single, quoted_double, bare in _HEREDOC_INTRODUCER.findall(line)
        ]
        if not delimiters:
            continue

        drop_body = not _heredoc_body_may_run(line)

        for delimiter in delimiters:
            body: list[str] = []
            terminator: str | None = None
            while index < len(lines):
                body_line = lines[index]
                index += 1
                if body_line.strip() == delimiter:
                    terminator = body_line
                    break
                body.append(body_line)
            # An unterminated heredoc has no provable end, so its "body" may be
            # ordinary commands the author expected to run. Keep it and scan.
            if not drop_body or terminator is None:
                kept.extend(_joined(body) if join else body)
            if terminator is not None:
                kept.append(terminator)
    return "\n".join(kept)


# A wrapper's own operand, such as the duration in `timeout 30 cmd`. Skipping
# only the wrapper name leaves that operand in the program position, so
# `timeout 30 kubectl delete pod` resolves to a program called "30" and every
# rule below misses it.
_WRAPPER_OPERAND = re.compile(r"\A\d+(\.\d+)?[smhd]?\Z")

# Programs that run their argument as the real command, so a rule written for
# the inner command should still see it. This is the wrapper set Claude Code
# strips before matching its own Bash permission rules, plus `sudo`, `env` and
# `exec`. `command -v` is deliberately absent: it looks a command up instead of
# running it.
_TRANSPARENT_WRAPPERS = frozenset(
    {
        "sudo",
        "timeout",
        "time",
        "nice",
        "nohup",
        "stdbuf",
        "command",
        "builtin",
        "noglob",
        "env",
        "exec",
    }
)

#: Wrapper options whose value is a separate token. Unskipped, that value reads
#: as the program: `sudo -u root git clean -fdx` would run something called "root".
_WRAPPER_VALUE_OPTIONS = {
    "sudo": frozenset({"-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-r", "-t", "-U"}),
    "env": frozenset({"-u", "-C", "-P", "--unset", "--chdir"}),
    "timeout": frozenset({"-s", "-k", "--signal", "--kill-after"}),
    "exec": frozenset({"-a"}),
}

#: Shell words that can stand before a command without being one, so the command
#: after `then` or `{` is judged like any other.
_SHELL_KEYWORDS = frozenset({"if", "then", "elif", "else", "while", "until", "do", "{", "!"})


def _program_and_args(segment: list[str]) -> tuple[str, list[str]] | None:
    """Return (program, remaining tokens), skipping leading shell keywords,
    env-assignments and wrappers that run their argument as the real command,
    so the checks below reason about what actually executes.
    """
    index = 0
    while index < len(segment):
        token = segment[index]
        if token in _SHELL_KEYWORDS:
            index += 1
            continue
        wrapper = token.rsplit("/", 1)[-1]
        if wrapper in _TRANSPARENT_WRAPPERS:
            # `command -v foo` queries rather than runs; do not step over it.
            if token == "command" and segment[index + 1 : index + 2] == ["-v"]:
                break
            index += 1
            # Step over the wrapper's own options and duration operand so the
            # next token really is the command it runs.
            value_options = _WRAPPER_VALUE_OPTIONS.get(wrapper, frozenset())
            while index < len(segment) and segment[index].startswith("-"):
                index += 2 if segment[index] in value_options else 1
            if index < len(segment) and _WRAPPER_OPERAND.match(segment[index]):
                index += 1
            continue
        if re.match(r"[A-Za-z_][A-Za-z0-9_]*=", token):
            index += 1
            continue
        if token.rsplit("/", 1)[-1] == "rtk":
            # `rtk <cmd>` is a transparent proxy: AGENTS.md routes noisy commands
            # through it and a hook rewrites `git status` into `rtk git status`
            # silently, so step over it (and `rtk proxy`) or `rtk git clean -fdx`
            # resolves to a program called "rtk" and matches nothing.
            # Meta commands (`rtk gain`) resolve to programs no rule matches.
            index += 1
            if segment[index : index + 1] == ["proxy"]:
                index += 1
            continue
        break
    if index >= len(segment):
        return None
    return segment[index], segment[index + 1 :]


#: Shared by `docker` and `podman`: global, `exec` and `compose` options that
#: take a separate value. See `_VALUE_TAKING_OPTIONS`.
_CONTAINER_VALUE_OPTIONS = frozenset(
    {
        "-c", "--context", "--config", "-H", "--host", "-l", "--log-level",
        "-e", "--env", "--env-file", "-u", "--user", "-w", "--workdir",
        "--detach-keys", "-f", "--file", "-p", "--project-name",
        "--project-directory", "--profile", "--index",
    }
)  # fmt: skip

#: Options whose value is a *separate* following token, keyed by program.
#:
#: Unskipped, the value lands in the positionals and displaces the meaningful
#: token: `git -c core.pager=cat clean -fdx` reads as subcommand
#: "core.pager=cat", and `ssh -p 2222 host "kubectl delete pod"` reads 2222 as
#: the destination. Both then match nothing.
#:
#: Only the separated spelling needs listing. `--git-dir=/x` and `-C/tmp` are
#: single tokens that never displace a positional.
_VALUE_TAKING_OPTIONS = {
    "git": frozenset(
        {"-c", "-C", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"}
    ),
    # ssh(1)'s value-taking options, in full. Both directions are unsafe: an
    # omission leaves a bypass, and a valueless option listed here swallows the
    # token after it, so the destination shifts and the remote command the
    # guard should scan disappears entirely. `-P` is the trap -- it took an
    # argument in neither current ssh(1) nor this list, though scp/sftp spell
    # their port option that way.
    "ssh": frozenset(
        {
            "-B", "-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i", "-J", "-L",
            "-l", "-m", "-O", "-o", "-p", "-Q", "-R", "-S", "-W", "-w",
        }
    ),
    # `xargs`' own options, so `_first_operand_index` can tell where its options
    # end and the command it runs begins. Only the spellings whose argument is
    # *required* belong here: GNU's optional-argument forms (`-e`, `-i`, `-l`,
    # and the `--eof` / `--replace` / `--max-lines` long spellings) take a value
    # only when it is attached, so listing them would swallow the command word
    # instead -- the same trap `ssh -P` was. `-J`, `-R` and `-S` are BSD's.
    "xargs": frozenset(
        {
            "-a", "-d", "-E", "-I", "-J", "-L", "-n", "-P", "-R", "-S", "-s",
            "--arg-file", "--delimiter", "--max-args", "--max-chars",
            "--max-procs", "--process-slot-var",
        }
    ),
    # The runners in `_COMMAND_RUNNERS`: their global options and those of the
    # subcommand that runs a command.
    "docker": _CONTAINER_VALUE_OPTIONS,
    "podman": _CONTAINER_VALUE_OPTIONS,
    "watch": frozenset({"-n", "--interval", "-q", "--equexit"}),
    "ionice": frozenset({"-c", "--class", "-n", "--classdata", "-p", "-P", "-u"}),
    "flock": frozenset({"-w", "--wait", "--timeout", "-E", "--conflict-exit-code"}),
    "devbox": frozenset({"-c", "--config", "-e", "--env", "--env-file", "--environment"}),
    "mise": frozenset({"-C", "--cd", "-E", "--env", "-j", "--jobs"}),
    "npx": frozenset({"-p", "--package", "-w", "--workspace"}),
    # Global options of the publishing tools, so the verb after them is found.
    "npm": frozenset({"-w", "--workspace", "--registry", "--prefix", "--userconfig"}),
    "pnpm": frozenset({"-C", "--dir", "-F", "--filter", "--registry"}),
    "yarn": frozenset({"--cwd", "--registry"}),
    "bun": frozenset({"--cwd"}),
    "cargo": frozenset({"-C", "-Z", "--color", "--config", "--manifest-path"}),
    "uv": frozenset({"--directory", "--project", "--config-file", "--color"}),
    "poetry": frozenset({"-C", "--directory", "-P", "--project"}),
    "gh": frozenset({"-R", "--repo"}),
}  # fmt: skip


def _value_options_for(program: str) -> frozenset:
    """Value-taking options for `program`, matching how the rules name it."""
    return _VALUE_TAKING_OPTIONS.get(program.rsplit("/", 1)[-1].lower(), frozenset())


def _normalize_options(
    args: list[str], value_options: frozenset = frozenset()
) -> tuple[set[str], list[str]]:
    """Split args into a set of short-option letters and positional arguments.

    Combined clusters (``-rf``), split short options (``-r`` ``-f``), and mapped
    long options (``--recursive`` -> ``r``) all reduce to the same letter set.
    Tokens after a ``--`` end-of-options marker are treated as positional only.
    A token in ``value_options`` consumes the one after it as its value, so the
    value is never mistaken for a positional -- see ``_VALUE_TAKING_OPTIONS``.
    """
    flags: set[str] = set()
    positionals: list[str] = []
    end_of_options = False
    skip_value = False
    for token in args:
        if skip_value:
            skip_value = False
            continue
        if end_of_options:
            positionals.append(token)
            continue
        if token == "--":
            end_of_options = True
            continue
        if token.startswith("--"):
            name = token.split("=", 1)[0]
            # An inline `--opt=value` carries its value already.
            skip_value = "=" not in token and name in value_options
            mapped = _LONG_OPTION_LETTERS.get(name)
            if mapped:
                flags.add(mapped)
            # Unknown long options carry no short letter; ignore them.
        elif token.startswith("-") and len(token) > 1:
            flags.update(token[1:])
            # Only the bare option takes a separate value; in a cluster
            # (`-rf`) or with the value attached (`-C/tmp`) it does not.
            skip_value = token in value_options
        else:
            positionals.append(token)
    return flags, positionals


def _first_operand_index(args: list[str], value_options: frozenset = frozenset()) -> int:
    """Index of the first non-option token, skipping any option's value operand.

    The complement of `_normalize_options`: that reports *what* the operands
    are, this reports *where* they start. A caller needs the second when the
    operands must keep their own flags, because rebuilding a command from
    `_normalize_options`' positionals discards them -- see the `xargs` branch of
    `_nested_payloads`.
    """
    index = 0
    skip_value = False
    while index < len(args):
        token = args[index]
        if skip_value:
            skip_value = False
        elif token == "--":
            return index + 1
        elif token.startswith("-") and len(token) > 1:
            # An inline `--opt=value` or `-I{}` carries its value already.
            skip_value = "=" not in token and token in value_options
        else:
            return index
        index += 1
    return index


# Shells that execute the argument after `-c` as a fresh command. Without
# stepping into these, `bash -c "kubectl delete pod"` reads as a single `bash`
# call whose arguments happen to contain words, and the destructive command
# inside it is invisible to every rule below. The `c` may sit in a cluster:
# `bash -lc` is the usual spelling for a login shell.
_PAYLOAD_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh"})
_PAYLOAD_FLAG = re.compile(r"\A-[A-Za-z]*c[A-Za-z]*\Z")

#: Database clients whose arguments can carry SQL. `DROP DATABASE` has no
#: program position of its own -- it is always an argument -- so it is scoped to
#: the clients that would run it rather than matched anywhere in the text.
_SQL_CLIENTS = frozenset({"psql", "mysql", "mariadb", "sqlite3"})

#: `<<<` feeds its operand to the program's stdin. When that program is a shell,
#: the operand is executed, so it is a nested payload like `-c` is -- unlike a
#: heredoc, which `_strip_heredoc_bodies` handles separately because its body
#: spans lines.
_HERESTRING = re.compile(r"<<<\s*(.+)$")

#: How deep to follow nested payloads. Two levels covers `ssh host "bash -c ..."`
#: without letting a crafted payload spin the guard.
_MAX_NESTING_DEPTH = 2


#: Programs that run a command given after their own arguments: the subcommands
#: that do so (empty when the program itself does), and how many operands come
#: before the command, such as the container or the lock file.
_COMMAND_RUNNERS: dict[str, tuple[frozenset[str], int]] = {
    "docker": (frozenset({"exec"}), 1),
    "podman": (frozenset({"exec"}), 1),
    "direnv": (frozenset({"exec"}), 1),
    "devbox": (frozenset({"run"}), 0),
    "mise": (frozenset({"exec", "x"}), 0),
    "flock": (frozenset(), 1),
    "ionice": (frozenset(), 0),
    "npx": (frozenset(), 0),
    "setsid": (frozenset(), 0),
    "watch": (frozenset(), 0),
}

#: `docker compose exec` and `docker container exec` name a group first.
_CONTAINER_GROUPS = frozenset({"compose", "container"})

#: Runners that also take the whole command as one option value.
_RUNNER_STRING_FLAGS = {
    "flock": frozenset({"-c", "--command"}),
    "mise": frozenset({"-c", "--command"}),
    "npx": frozenset({"-c", "--call"}),
}


def _runner_payloads(program: str, args: list[str]) -> list[str]:
    """The command a `_COMMAND_RUNNERS` program runs, as text to scan."""
    subcommands, operands = _COMMAND_RUNNERS[program]
    value_options = _value_options_for(program)
    rest = args
    if subcommands:
        rest = rest[_first_operand_index(rest, value_options) :]
        if program in {"docker", "podman"} and rest[:1] and rest[0] in _CONTAINER_GROUPS:
            rest = rest[1:]
            rest = rest[_first_operand_index(rest, value_options) :]
        if not rest or rest[0] not in subcommands:
            return []
        rest = rest[1:]
    if program == "mise" and "--" in rest:
        # The operands before `--` are tool versions, any number of them.
        return [shlex.join(rest[rest.index("--") + 1 :])]
    for index, token in enumerate(rest):
        if token == "--":
            break
        if token in _RUNNER_STRING_FLAGS.get(program, ()):
            return rest[index + 1 : index + 2]
    for _ in range(operands):
        rest = rest[_first_operand_index(rest, value_options) + 1 :]
    rest = rest[_first_operand_index(rest, value_options) :]
    # `watch` joins its arguments for `sh -c`; the others exec the argv.
    return [" ".join(rest) if program == "watch" else shlex.join(rest)]


def _nested_payloads(program: str, args: list[str]) -> list[str]:
    """Command strings this invocation hands to another interpreter."""
    if program in _PAYLOAD_SHELLS:
        for index, token in enumerate(args):
            if _PAYLOAD_FLAG.match(token):
                return args[index + 1 : index + 2]
        return []
    if program == "eval":
        # The shell joins the arguments with spaces and runs the result.
        return [" ".join(args)]
    if program == "ssh":
        # The first operand is the destination; everything after it is the remote
        # command, sliced verbatim so it keeps its own flags (rebuilding from
        # positionals reduces `ssh host rm -rf /` to `/`).
        # Joined with plain spaces because ssh(1) does the same: it concatenates
        # the arguments and hands the string to the remote *shell*, so
        # `ssh host sh -c 'rm -rf /'` really runs `sh -c rm -rf /`. Don't re-quote.
        index = _first_operand_index(args, _value_options_for(program))
        return [" ".join(args[index + 1 :])] if index + 1 < len(args) else []
    if program == "xargs":
        # Followed whatever flags are present. Claude Code treats only a flagless
        # `xargs` as transparent, which suits an *allow* rule; a deny rule must
        # look, since `xargs -I{} kubectl delete pod {}` still runs it.
        # Sliced from the original tokens: rebuilding from positionals strips the
        # run command's flags, so `xargs rm -rf /` would reduce to `rm /`.
        # Re-quoted, unlike `ssh`: xargs execs the argv it was given, so a quoted
        # token stays one argument. Space-joining would turn
        # `["sh", "-c", "rm -rf /"]` into `sh -c rm -rf /` and lose the payload.
        index = _first_operand_index(args, _value_options_for(program))
        return [shlex.join(args[index:])] if index < len(args) else []
    if program == "find":
        # Each action's command runs to a `;`, which already ended the segment,
        # or to a `+`.
        return [
            shlex.join(itertools.takewhile(lambda token: token != "+", args[index + 1 :]))
            for index, token in enumerate(args)
            if token in _FIND_EXEC_ACTIONS
        ]
    if program in _COMMAND_RUNNERS:
        return _runner_payloads(program, args)
    return []


def _names_whole_tree(pathspecs: list[str]) -> bool:
    """Whether a pathspec covers the current directory, a parent, or the whole repository."""
    return any(
        spec in {":", ":/", "*", "./*", ":/*"}
        or all(part in {".", ".."} for part in os.path.normpath(spec).split("/"))
        for spec in pathspecs
    )


def _is_destructive_git(args: list[str], flags: set[str], positionals: list[str]) -> bool:
    """Whether a git invocation destroys uncommitted work, a ref, or published history.

    Matched on the subcommand *plus the flag that makes it destructive*, never
    the subcommand alone -- that is the whole precision budget here. `git
    checkout main`, `git restore --source=HEAD~1 file.ts`, `git stash`, `git
    branch -d merged` and `git push origin main` are ordinary work and stay
    allowed; only their forcing spellings are denied.

    A pathspec counts as a flag here when it names the whole tree: `git restore
    .` and `git checkout -- .` discard every uncommitted change, while undoing
    one named file is routine.

    `--force-with-lease` is deliberately left allowed. Refusing to overwrite
    work it has not seen is the entire point of that spelling, so denying it
    would push people toward plain `--force`, which is worse. It carries no
    short letter, so `_normalize_options` never folds it into `f`.

    `reflog expire` is here for the same reason the rest are: `reset --hard` and
    `branch -D` are survivable *because* the reflog exists, so destroying the
    reflog is what makes every other entry unrecoverable.
    """
    if not positionals:
        return False
    verb = positionals[0]
    operands = positionals[1:]
    force = "f" in flags
    if verb == "checkout":
        # `-f` always means "discard whatever is in the worktree", with or
        # without a pathspec, so no operand is required.
        return force or _names_whole_tree(operands)
    if verb == "restore":
        # `--worktree` is restore's own spelling for discarding, and what it does
        # unless `--staged` limits it to the index.
        if force or "--worktree" in args or "W" in flags:
            return True
        return not ("--staged" in args or "S" in flags) and _names_whole_tree(operands)
    if verb == "switch":
        return force or "--discard-changes" in args
    if verb == "clean":
        verb_at = _first_operand_index(args, _value_options_for("git"))
        return _is_destructive_git_clean(args[verb_at + 1 :])
    if verb == "reset":
        return "--hard" in args
    if verb == "stash":
        return bool(operands) and operands[0] in {"clear", "drop"}
    if verb == "branch":
        return "D" in flags or ("d" in flags and force)
    if verb == "push":
        # A leading `+` forces that one refspec; `--mirror` forces every ref and
        # deletes the ones missing locally.
        return force or "--mirror" in args or any(spec.startswith("+") for spec in operands)
    if verb == "filter-branch":
        # Unconditional: rewriting every commit is the only thing it does.
        return True
    if verb == "update-ref":
        return "d" in flags
    if verb == "reflog":
        return bool(operands) and operands[0] == "expire"
    return False


def _is_destructive_intent(
    program: str, args: list[str], segment: list[str], flags: set[str], positionals: list[str]
) -> bool:
    """Whether this invocation is one of the intents with no option-spelling bypass.

    Matched on the *program position* rather than anywhere in the command text.
    A regex over raw text is both noisier and leakier: it fires on any mention --
    a search pattern, a commit message, documentation -- while missing the
    ordinary spellings that put an option between the verb and its object, so
    `kubectl -n default delete deployment` slips straight through.
    """
    if program == "rm" and any(token == "sudo" for token in segment):
        return True
    if program == "git":
        return _is_destructive_git(args, flags, positionals)
    if program == "dropdb":
        return True
    if program == "kubectl" and "delete" in positionals:
        return True
    if program == "aws" and any(token.startswith("delete") for token in positionals):
        return True
    if program in _SQL_CLIENTS:
        return any("drop database" in token.lower() for token in args)
    return False


def _herestring_payloads(command: str) -> list[str]:
    """Operands of `<<<` on a line whose program is a shell, which executes them."""
    payloads: list[str] = []
    for line in command.splitlines():
        match = _HERESTRING.search(line)
        if match is None:
            continue
        program = _line_program(line)
        if program is None or program not in _SHELL_PROGRAMS:
            continue
        try:
            tokens = shlex.split(match.group(1))
        except ValueError:
            tokens = [match.group(1)]
        if tokens:
            payloads.append(tokens[0])
    return payloads


#: Which rule denied a command. A key rather than a bool because two of them
#: teach something the generic message cannot -- see `main`.
_DESTRUCTIVE = "destructive"
_RIPGREP_REPLACE = "ripgrep-replace"
_PIPE_TO_SHELL = "pipe-to-shell"
_UNRESOLVABLE_DELETE = "unresolvable-delete"


def _is_bare_interpreter(program: str, args: list[str]) -> bool:
    """Whether this invocation would execute *stdin* rather than a named script.

    `sh`, `bash -s`, `python3 -` read their program from stdin, so a fetch piped
    into one runs remote content. `sh ./install.sh`, `bash -c 'ls'` and `python3
    -m json.tool` all name what they run, and are ordinary.

    Tokens after `--` are arguments *for* the stdin script (`curl ... | sh -s --
    --yes`), so they are not a script operand and do not make it safe.
    """
    if program not in _STDIN_INTERPRETERS:
        return False
    for token in args:
        if token == "--":
            return True
        if not token.startswith("-"):
            return False
    return True


def _fetches_into_an_interpreter(segments: list[_Segment]) -> bool:
    """Whether one segment fetches a URL while another runs an interpreter on stdin.

    Segments do not keep the operator that joined them, so this cannot literally
    require a pipe; the bare-interpreter test does that work instead. It is also
    what keeps the two-step form allowed -- `curl -o x.sh URL; sh ./x.sh` names
    its script -- because fetching is not the problem and a shell with an
    operand is ordinary. So is an interpreter with its own stdin redirect, such
    as `curl -o a.json URL && python3 - <<'PY'`: it never reads the download.

    This is a speed bump, not a boundary: fetching to a file and running it in
    two steps is still possible, and that is fine. The value is that the
    one-liner an agent just read in a README stops being frictionless.
    """
    fetches = False
    interprets = False
    for segment in segments:
        parsed = _program_and_args(segment.tokens)
        if parsed is None:
            continue
        program, args = parsed
        program = program.rsplit("/", 1)[-1].lower()
        if program in _FETCH_PROGRAMS:
            fetches = True
        if _is_bare_interpreter(program, args) and not segment.own_stdin:
            interprets = True
    return fetches and interprets


#: A `$(...)` or backtick substitution. Its result is spliced into the command
#: line, so an interpreter handed one runs whatever it produced.
_COMMAND_SUBSTITUTION = re.compile(r"\$\(([^)]*)\)|`([^`]*)`")


def _substitution_fetches(payload: str) -> bool:
    """Whether a nested payload is a command substitution that fetches a URL.

    `sh -c "$(curl -fsSL https://example.com/i.sh)"` is the spelling most
    install docs publish, so it is the one an agent is most likely to copy. The
    substitution arrives as a single argument token, which is why the
    segment-relationship rule above cannot see it.
    """
    for dollar_form, backtick_form in _COMMAND_SUBSTITUTION.findall(payload):
        if _line_program(dollar_form or backtick_form) in _FETCH_PROGRAMS:
            return True
    return False


def _matched_rule(program: str, args: list[str], segment: list[str]) -> str | None:
    """Which deny rule this single command segment matches, or None.

    One dispatcher for every per-segment rule, so `_find_destructive_rule` can
    apply all of them at every nesting level. Keeping the option-normalized
    rules in a second, flat pass is exactly what let `sh -c 'rm -rf ~'` through
    while `sh -c 'dropdb prod'` was denied: a new rule added to
    that pass would have inherited the same gap silently.
    """
    flags, positionals = _normalize_options(args, _value_options_for(program))
    if _is_destructive_intent(program, args, segment, flags, positionals):
        return _DESTRUCTIVE
    if _is_destructive_rm(program, flags, positionals):
        return _DESTRUCTIVE
    if _is_unresolvable_delete(program, args, flags, positionals):
        return _UNRESOLVABLE_DELETE
    if _is_ripgrep_replace_cluster(program, args):
        return _RIPGREP_REPLACE
    return None


_IRREVERSIBLE = "irreversible"

#: `(program, verb)` pairs that change something no later command can take back.
_IRREVERSIBLE_VERBS = frozenset(
    {
        *((tool, "publish") for tool in ("npm", "pnpm", "yarn", "bun", "cargo", "uv", "poetry")),
        ("npm", "unpublish"),
        ("gem", "push"),
        ("mix", "hex.publish"),
        ("twine", "upload"),
    }
)


def _is_dry_run(program: str, args: list[str], flags: set[str]) -> bool:
    """Whether the invocation only previews, or only prints help."""
    options = args[: args.index("--")] if "--" in args else args
    if {"--dry-run", "--dry-run=true", "--help", "-h"}.intersection(options):
        return True
    return program in {"cargo", "git"} and "n" in flags


def _irreversible_rule(program: str, args: list[str], segment: list[str]) -> str | None:
    """`_IRREVERSIBLE` if this segment publishes or deletes something remote."""
    flags, positionals = _normalize_options(args, _value_options_for(program))
    if program == "cargo":
        # `cargo +nightly publish` names a toolchain before the verb.
        positionals = [word for word in positionals if not word.startswith("+")]
    if not positionals or _is_dry_run(program, args, flags):
        return None
    verb = positionals[0]
    if program == "git":
        matched = verb == "push" and (
            "d" in flags
            or "--prune" in args
            or any(spec.startswith(":") and len(spec) > 1 for spec in positionals[1:])
        )
    elif program == "gh":
        matched = positionals[:2] in (["release", "delete"], ["repo", "delete"])
    elif program.startswith("python"):
        matched = any(args[at : at + 3] == ["-m", "twine", "upload"] for at in range(len(args) - 2))
    else:
        if program == "yarn" and positionals[:1] == ["npm"]:
            verb = positionals[1] if len(positionals) > 1 else ""
        matched = (program, verb) in _IRREVERSIBLE_VERBS
    return _IRREVERSIBLE if matched else None


def _find_destructive_rule(
    command: str,
    depth: int = 0,
    match: Callable[[str, list[str], list[str]], str | None] = _matched_rule,
) -> str | None:
    """Scan a command, following payloads handed to a nested interpreter.

    `match` judges one command segment, so another set of rules can walk the
    same nesting.
    """
    if depth > _MAX_NESTING_DEPTH:
        return None
    for payload in _herestring_payloads(command):
        rule = _find_destructive_rule(payload, depth + 1, match)
        if rule is not None:
            return rule
    segments = _segments(command)
    if _fetches_into_an_interpreter(segments):
        return _PIPE_TO_SHELL
    for segment in segments:
        parsed = _program_and_args(segment.tokens)
        if parsed is None:
            continue
        program, args = parsed
        program = program.rsplit("/", 1)[-1].lower()
        rule = match(program, args, segment.tokens)
        if rule is not None:
            return rule
        for payload in _nested_payloads(program, args):
            if not payload:
                continue
            if (program == "eval" or program in _STDIN_INTERPRETERS) and _substitution_fetches(
                payload
            ):
                return _PIPE_TO_SHELL
            rule = _find_destructive_rule(payload, depth + 1, match)
            if rule is not None:
                return rule
    return None


# Targets that make a recursive force-delete catastrophic rather than routine.
# Exact matches; `_is_catastrophic_target` also handles the prefixed forms.
_CATASTROPHIC_TARGETS = frozenset({"/", "~", "/*", "~/*", "$HOME", "${HOME}", "$HOME/*"})


def _normalize_target(arg: str) -> str:
    """`arg` with redundant separators and `..` segments collapsed.

    `os.path.normpath` leaves exactly two leading slashes alone -- POSIX
    reserves `//` for the implementation -- so a path made only of separators is
    folded to "/" here instead.
    """
    normalized = os.path.normpath(arg)
    return "/" if set(normalized) == {"/"} else normalized


def _resolve_home() -> str | None:
    """The invoking user's home directory, normalized, or None if unusable.

    Resolved once per process: each hook invocation is a fresh interpreter, so
    there is nothing to invalidate, and a test can pin it through the
    environment.
    """
    home = os.path.expanduser("~")
    if not home or home == "~":
        return None
    normalized = _normalize_target(home)
    # A home of "/" -- a root shell with HOME=/ -- would make every absolute
    # path catastrophic and the guard useless. The root check covers that case
    # on its own.
    return None if normalized == "/" else normalized


_REAL_HOME = _resolve_home()


def _is_within(path: str, base: str) -> bool:
    """Whether `path` is `base` or sits under it, compared by whole segments.

    A raw `startswith` would read a sibling like `<home>XYZ` as living under
    `<home>`.
    """
    return path == base or path.startswith(base.rstrip("/") + "/")


def _project_directories() -> list[str]:
    """Where the session is working: the hook's cwd and the project Claude Code names."""
    candidates = [os.environ.get("CLAUDE_PROJECT_DIR", "")]
    # A deleted cwd has nothing left in it to protect.
    with suppress(OSError):
        candidates.append(os.getcwd())
    return [_normalize_target(path) for path in candidates if os.path.isabs(path)]


#: Deleting one of these, or a directory that holds one, takes the user's work.
_WORK_DIRECTORIES = [
    path for path in (_REAL_HOME, *_project_directories()) if path is not None and path != "/"
]

#: Directories holding other users' homes and mounted disks.
_MOUNT_PARENTS = frozenset({"/users", "/home", "/volumes", "/mnt", "/media"})


def _holds_work(path: str) -> bool:
    """Whether `path` is a mount point, a home, or a directory containing the user's work.

    Compared without case, since macOS and Windows filesystems ignore it.
    """
    folded = path.casefold()
    if folded in _MOUNT_PARENTS or os.path.dirname(folded) in _MOUNT_PARENTS:
        return True
    return any(_is_within(work.casefold(), folded) for work in _WORK_DIRECTORIES)


def _is_catastrophic_target(arg: str) -> bool:
    """Whether an `rm` operand names the filesystem root, the user's home, or a parent of work.

    Three spellings reach here, and the same deletion must be denied in all of
    them. Nothing expands an operand before this point -- shlex does not glob,
    and no shell runs -- so the literal `~`, `$HOME` and `${HOME}` forms are
    matched textually, and they must keep working when `$HOME` is unset or names
    someone other than the invoking user.

    The *expanded absolute* form arrives just as literally, and is the one a
    tool is most likely to produce, since anything that resolves a path before
    handing it over emits it. Matching it needs the real home, so that branch is
    separate: a tilde path and its expanded absolute twin name the same
    directory, so both must get the same verdict.
    """
    if arg in _CATASTROPHIC_TARGETS:
        return True
    if arg.startswith(("~/", "$HOME/", "${HOME}/")):
        return True
    normalized = _normalize_target(arg)
    if normalized == "/":
        return True
    if _REAL_HOME is not None and _is_within(normalized, _REAL_HOME):
        return True
    # Left to the unverifiable-target rule, whose message explains the glob.
    if _is_unverifiable_target(arg):
        return False
    # `<dir>/*` empties the directory.
    normalized = normalized.removesuffix("/*")
    return os.path.isabs(normalized) and _holds_work(normalized)


def _is_destructive_rm(program: str, flags: set[str], positionals: list[str]) -> bool:
    if program.lower() != "rm":
        return False
    recursive = "r" in flags or "R" in flags
    force = "f" in flags
    if not (recursive and force):
        return False
    return any(_is_catastrophic_target(arg) for arg in positionals)


# A target the shell rewrites before the program sees it. The hook sees the raw
# token, so a command substitution (`$(`, which shlex splits into a bare `$`
# token when unquoted), a backtick or a brace list names a path it cannot
# verify. `~user` resolves to somebody else's home.
_UNRESOLVABLE_TARGET = re.compile(r"\$\(|\$\Z|`|\{[^{}\s]*(?:,|\.\.)[^{}\s]*\}|\A~[^/]")
_GLOB_CHARS = re.compile(r"[*?\[]")


def _is_unverifiable_target(arg: str) -> bool:
    """Whether a delete operand cannot be checked, or is a glob too broad to trust.

    A glob in the last component of a project-relative path (`build/*`) is
    ordinary and stays allowed. A glob is refused when it expands directly under
    the filesystem root (`/Volumes/Lil*`, `/*`) or under `..`, because the match
    set there is the user's other work rather than this project's.
    """
    if _UNRESOLVABLE_TARGET.search(arg):
        return True
    if not _GLOB_CHARS.search(arg):
        return False
    # A variable followed by a glob (`"$DIR"/*`) is the unset-variable-becomes-`/*`
    # case. A plain `$VAR/path` stays allowed: a scoped delete under a variable
    # prefix is routine, and `test_scoped_deletes_are_still_allowed` pins that.
    if "$" in arg:
        return True
    components = arg.split("/")
    first_glob = next(i for i, part in enumerate(components) if _GLOB_CHARS.search(part))
    prefix = [part for part in components[:first_glob] if part]
    if arg.startswith("/"):
        return len(prefix) <= 1
    return bool(prefix) and all(part == ".." for part in prefix)


def _is_filesystem_root_or_home(arg: str) -> bool:
    normalized = _normalize_target(arg)
    return normalized in {"/", "~"} or (_REAL_HOME is not None and normalized == _REAL_HOME)


_FIND_GLOBAL_OPTIONS = frozenset({"-H", "-L", "-P", "-E", "-X", "-d", "-s", "-x"})
_FIND_EXEC_ACTIONS = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
_INLINE_CODE_FLAGS = frozenset({"-c", "-e", "-p", "--eval", "--print"})
_INLINE_INTERPRETER = re.compile(r"\A(?:python[\d.]*|node|bun|deno|ruby|perl)\Z")
# A recursive-capable delete call whose first argument is not a string literal.
# `shutil.rmtree('build')` names its target and is ordinary; `rmtree(d)` does not.
_INLINE_DYNAMIC_DELETE = re.compile(
    r"\b(?:rmtree|rmSync|removedirs)\(\s*[^'\"\s)]|\bfs\.(?:promises\.)?rm\(\s*[^'\"\s)]"
)


def _is_unresolvable_delete(
    program: str, args: list[str], flags: set[str], positionals: list[str]
) -> bool:
    """Whether a delete names a target the hook cannot verify.

    Complements `_is_destructive_rm`, which only knows the literal catastrophic
    spellings. The failure this exists for is a glob or variable the shell
    widens before `rm` runs: `rm -rf "/Volumes/Lil"*` took a whole external
    volume, and no literal-path rule can see that.

    Scoped to deletes that recurse, plus the other tools that delete a tree
    (`find -delete`, `rsync --delete`) and inline interpreter code. A literal
    `rm -r dist`, `find . -name '*.pyc' -delete` and `shutil.rmtree('build')`
    all stay allowed. An inline script fed through a heredoc is stdin data
    that `_strip_heredoc_bodies` drops, so it is not examined.
    """
    if program == "rm":
        return ("r" in flags or "R" in flags) and any(
            _is_unverifiable_target(arg) for arg in positionals
        )
    if program == "find":
        index = 0
        while index < len(args) and args[index] in _FIND_GLOBAL_OPTIONS:
            index += 1
        starts = []
        while index < len(args) and not args[index].startswith(("-", "(", "!")):
            starts.append(args[index])
            index += 1
        expression = args[index:]
        deletes = "-delete" in expression or any(
            token in _FIND_EXEC_ACTIONS
            and expression[position + 1 : position + 2]
            and expression[position + 1].rsplit("/", 1)[-1] in {"rm", "unlink"}
            for position, token in enumerate(expression)
        )
        return deletes and any(
            _is_unverifiable_target(s) or _is_filesystem_root_or_home(s) for s in starts
        )
    if program == "rsync":
        operands = [arg for arg in args if not arg.startswith("-")]
        if not any(arg.startswith("--delete") for arg in args) or not operands:
            return False
        return _is_unverifiable_target(operands[-1]) or _is_filesystem_root_or_home(operands[-1])
    if _INLINE_INTERPRETER.match(program) and any(arg in _INLINE_CODE_FLAGS for arg in args):
        return any(_INLINE_DYNAMIC_DELETE.search(arg) for arg in args)
    return False


def _is_destructive_git_clean(args: list[str]) -> bool:
    """Whether the arguments after `git clean` are anything but a dry run or a help request.

    What it deletes, git cannot restore. `-f` is not required here: `-i` deletes
    without it, and so does any run under `clean.requireForce=false`, which may
    come from `-c`, the environment or a config file this hook never sees.
    """
    dry_run = False
    skip_value = False
    for token in args:
        if skip_value:
            skip_value = False
        elif token == "--":
            break
        elif token in {"--dry-run", "--no-dry-run"}:
            dry_run = token == "--dry-run"
        elif token == "--help":
            return False
        elif token == "--exclude":
            skip_value = True
        elif token.startswith("-") and not token.startswith("--"):
            # `-e` takes the rest of the cluster, or the next token, as a pattern.
            letters, has_exclude, pattern = token[1:].partition("e")
            skip_value = bool(has_exclude) and not pattern
            if "h" in letters:
                return False
            dry_run = dry_run or "n" in letters
    return not dry_run


def _is_ripgrep_replace_cluster(program: str, args: list[str]) -> bool:
    """True if an ``rg`` invocation bundles ``-r`` with another short flag.

    ripgrep's ``-r`` is ``--replace`` (takes an argument), not grep's
    ``--recursive`` -- ripgrep already searches recursively by default. A
    bundled cluster like ``-rn`` or an attached value like ``-rQQQ`` is
    indistinguishable from a typo'd ``--recursive``, so treat any short-option
    token longer than ``-r`` alone as suspect. A standalone ``-r`` token
    (``--replace`` with its value as a separate argument) is left alone.
    """
    if program.lower() != "rg":
        return False
    for token in args:
        if token == "--":
            break
        if token.startswith("--"):
            continue
        if token.startswith("-") and len(token) > 2 and "r" in token[1:]:
            return True
    return False


def _ripgrep_deny_message(command: str) -> str:
    return (
        "Blocked: '-r' in this rg command is ripgrep's --replace, not grep's --recursive."
        " ripgrep searches recursively by DEFAULT."
        "\n  rg -n PAT DIR        # line numbers, recursive by default"
        "\n  rg PAT DIR           # recursive by default"
        "\n  rg -r REPL PAT FILE  # only if you genuinely want --replace"
        f"\nCommand: {command}"
    )


def _pipe_to_shell_deny_message(command: str) -> str:
    return (
        "Blocked: this feeds fetched remote content straight into an interpreter."
        " Whatever that URL serves at this moment is what runs, unreviewed."
        "\n  curl -fsSL URL -o install.sh   # fetch it"
        "\n  less install.sh                # read what it actually does"
        "\n  sh ./install.sh                # then run it"
        f"\nCommand: {command}"
    )


def _unresolvable_delete_deny_message(command: str) -> str:
    return (
        "Blocked: this deletes a target the hook cannot resolve before the shell runs"
        " (a variable, command substitution, brace expansion, or a glob that reaches"
        " a filesystem root or a parent directory). An unset or wrong value, or a glob"
        " that matches more than intended, deletes something else."
        "\n  rm -r build/ dist/     # name the literal paths"
        "\n  ls -d PATTERN          # or list what a glob matches first, then delete those"
        "\nIf the target really is dynamic, ask the user to run it."
        f"\nCommand: {command}"
    )


class _Reader(NamedTuple):
    """How a program that prints files names them. Letters are short options.

    `quiet` options make it print a count, a file name or nothing.
    """

    #: The first operand is a pattern or script, unless an option supplies it.
    script: bool = False
    #: Options that take a value, and those among them that supply the script.
    values: str = ""
    supplies: str = ""
    quiet: str = ""
    quiet_long: frozenset[str] = frozenset()


_SEARCH_QUIET = frozenset(
    {
        "--quiet",
        "--silent",
        "--count",
        "--count-matches",
        "--files",
        "--files-with-matches",
        "--files-without-match",
    }
)
_GREP = _Reader(True, "efmABCdD", "ef", "qclL", _SEARCH_QUIET)
_RIPGREP = _Reader(True, "efgtTmABCrjMdE", "ef", "qcl", _SEARCH_QUIET)
_ACK = _Reader(True, "mABCgG", "", "clL", _SEARCH_QUIET)
_AWK = _Reader(True, "Fvf", "f")
_PLAIN = _Reader()

#: Programs whose output is the content of the files they are given.
_READERS = {
    **dict.fromkeys(("grep", "egrep", "fgrep", "zgrep", "ugrep"), _GREP),
    "rg": _RIPGREP,
    **dict.fromkeys(("ag", "ack"), _ACK),
    **dict.fromkeys(("awk", "gawk", "mawk", "nawk"), _AWK),
    **dict.fromkeys(("sed", "gsed"), _Reader(True, "ef", "ef", "i", frozenset({"--in-place"}))),
    "jq": _Reader(True, "fL", "f"),
    "yq": _Reader(True, "opI", "", "i", frozenset({"--inplace"})),
    "diff": _Reader(quiet="q", quiet_long=frozenset({"--brief"})),
    **dict.fromkeys(
        (
            "cat", "tac", "nl", "head", "tail", "less", "more", "most", "bat", "batcat",
            "strings", "xxd", "hexdump", "hd", "od", "base64", "base32", "rev", "cut",
            "sort", "uniq", "paste", "column", "fold", "fmt", "pr", "expand", "unexpand",
            "comm", "zcat",
        ),
        _PLAIN,
    ),
}  # fmt: skip

#: Long options of the `script` readers that take a separate value, those that
#: supply the script, and those that name the files to search.
_READER_GLOB_OPTIONS = frozenset({"--glob", "--iglob", "--include"})
_READER_SCRIPT_OPTIONS = frozenset({"--regexp", "--file", "--expression", "--from-file"})
_READER_VALUE_OPTIONS = (
    _READER_GLOB_OPTIONS
    | _READER_SCRIPT_OPTIONS
    | {
        "--after-context", "--assign", "--before-context", "--context", "--encoding",
        "--exclude", "--exclude-dir", "--exclude-from", "--field-separator", "--max-columns",
        "--max-count", "--max-depth", "--replace", "--sort", "--sortr", "--threads", "--type",
        "--type-not",
    }
)  # fmt: skip

#: `jq` options followed by a name and a value.
_JQ_PAIR_OPTIONS = frozenset({"--arg", "--argjson", "--slurpfile", "--rawfile"})

_YQ_SUBCOMMANDS = frozenset({"e", "eval", "ea", "eval-all"})


def _printed_files(program: str, args: list[str]) -> tuple[list[str], list[str]] | None:
    """The files this command prints and the globs it searches, or None if it prints no content."""
    if program == "dd":
        return [token[3:] for token in args if token.startswith("if=")], []
    reader = _READERS.get(program)
    if reader is None:
        return None
    operands: list[str] = []
    globs: list[str] = []
    has_script = not reader.script
    tokens = iter(args)
    for token in tokens:
        if token == "--":
            operands.extend(tokens)
        elif token.startswith("--"):
            name, inline, value = token.partition("=")
            if name in reader.quiet_long:
                return None
            if name in _JQ_PAIR_OPTIONS:
                next(tokens, None)
                next(tokens, None)
            elif reader.script and name in _READER_VALUE_OPTIONS:
                value = value if inline else next(tokens, "")
                has_script = has_script or name in _READER_SCRIPT_OPTIONS
                if name in _READER_GLOB_OPTIONS:
                    globs.append(value)
        elif token.startswith("-") and len(token) > 1:
            for position, letter in enumerate(token[1:], start=2):
                if letter in reader.quiet:
                    return None
                if letter in reader.values:
                    # The rest of the cluster is the value, else the next token is.
                    value = token[position:] or next(tokens, "")
                    has_script = has_script or letter in reader.supplies
                    if letter == "g" and program == "rg":
                        globs.append(value)
                    break
        else:
            operands.append(token)
    if program == "yq" and operands[:1] and operands[0] in _YQ_SUBCOMMANDS:
        del operands[0]
    if not has_script:
        del operands[:1]
    return operands, [value for value in globs if not value.startswith("!")]


def _prints_substitutions(tokens: list[str]) -> bool:
    """Whether a command shows the results of the substitutions in its arguments.

    Others use the result: `export $(grep -v '^#' .env | xargs)` loads a file
    the way `source .env` does.
    """
    parsed = _program_and_args(tokens)
    return parsed is not None and parsed[0].rsplit("/", 1)[-1] in {"echo", "printf"}


def _scope_directory(scope: _Scope, start: str) -> str:
    """Where a scope's commands run, taken from the enclosing scope on first use."""
    if scope.directory is None:
        scope.directory = _scope_directory(scope.parent, start) if scope.parent else start
    return scope.directory


def _is_captured(scope: _Scope | None) -> bool:
    """Whether output from this scope goes to a command that does not print it."""
    while scope is not None:
        if scope.host is not None and not _prints_substitutions(scope.host):
            return True
        scope = scope.parent
    return False


def _printed_paths(command: str, directory: str, depth: int = 0) -> Iterator[str]:
    """Paths whose content a command prints, following `cd` and nested payloads.

    Relative to where the scan started. A shell glob is yielded as written and
    as the files it matches; `grep x *` therefore ignores directories, like a
    recursive search. This stops accidental reads: `python3 -c`, a recursive
    search and a copy under another name still reach the content.
    """
    if depth > _MAX_NESTING_DEPTH:
        return
    for payload in _herestring_payloads(command):
        yield from _printed_paths(payload, directory, depth + 1)
    for segment in _segments(command):
        here = _scope_directory(segment.scope, directory)
        parsed = _program_and_args(segment.tokens)
        if parsed is None or _is_captured(segment.scope):
            continue
        program, args = parsed
        program = program.rsplit("/", 1)[-1].lower()
        if program in {"cd", "pushd"}:
            target = next((token for token in args if not token.startswith("-")), None)
            if target is not None:
                segment.scope.directory = os.path.join(here, os.path.expanduser(target))
            continue
        if program in {"echo", "printf"}:
            for dollar_form, backtick_form in _COMMAND_SUBSTITUTION.findall(" ".join(args)):
                yield from _printed_paths(dollar_form or backtick_form, here, depth + 1)
            continue
        if program == "read" and "rtk" in segment.tokens:
            # `rtk read FILE` prints a file; the shell's own `read` names variables.
            program = "cat"
        printed = _printed_files(program, args)
        if printed is not None:
            operands, globs = printed
            if segment.stdin_file is not None:
                operands.append(segment.stdin_file)
            for name in (*operands, *globs):
                yield os.path.normpath(os.path.join(here, name))
            for name in operands:
                if glob.has_magic(name):
                    pattern = os.path.normpath(os.path.join(here, name))
                    yield from (path for path in glob.iglob(pattern) if os.path.isfile(path))
        for payload in _nested_payloads(program, args):
            # A remote command starts in the remote home directory.
            yield from _printed_paths(payload, "" if program == "ssh" else here, depth + 1)


def _raven_secrets_module():
    """Import the shared ``raven_secrets.py`` that ships in the same hooks component."""
    path = Path(__file__).resolve().parents[2] / ".raven" / "git-hooks" / "lib" / "raven_secrets.py"
    name = "raven_secrets_for_bash_guard"
    spec = importlib.util.spec_from_file_location(
        name, path, loader=SourceFileLoader(name, str(path))
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"could not load raven_secrets from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _start_directories(payload: dict) -> tuple[Path, str]:
    """The project directory, and the session's directory relative to it.

    A session that has moved into `secrets/` is reading secrets, while a whole
    checkout that sits under a directory with that name is ordinary work.
    """
    cwd = payload.get("cwd")
    current = Path(cwd) if isinstance(cwd, str) and cwd else Path.cwd()
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    if project:
        with suppress(ValueError, OSError):
            root = Path(project).resolve()
            return root, str(current.resolve().relative_to(root))
    return current, ""


def _raven_config_module():
    """Import the ``raven_config.py`` that ships in the same hooks component."""
    path = Path(__file__).resolve().parents[2] / ".raven" / "git-hooks" / "lib" / "raven_config.py"
    name = "raven_config_for_bash_guard"
    spec = importlib.util.spec_from_file_location(
        name, path, loader=SourceFileLoader(name, str(path))
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"could not load raven_config from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _irreversible_decision(start: Path) -> tuple[str, str]:
    """`[hooks] irreversible_commands_decision`, and why it could not be read, if it could not.

    `ask` unless the nearest `.raven/config.toml` says `warn`.
    """
    config = next(
        (
            path
            for directory in (start, *start.parents)
            if (path := directory / ".raven" / "config.toml").is_file()
        ),
        None,
    )
    if config is None:
        return "ask", ""
    problem = f"[hooks] irreversible_commands_decision in {config} could not be read"
    try:
        raven_config = _raven_config_module()
    except (ImportError, OSError) as error:
        return "ask", f"{problem}: {error}"
    try:
        values = raven_config.read_config(config) or {}
    except raven_config.RavenConfigError as error:
        return "ask", f"{problem}: {error}"
    raw = values.get("hooks", {}).get("irreversible_commands_decision")
    if raw is None:
        return "ask", ""
    decision = raw.strip().strip("\"'").lower()
    if decision in {"ask", "warn"}:
        return decision, ""
    return "ask", (
        f'[hooks] irreversible_commands_decision in .raven/config.toml is {raw}, not "ask" or "warn"'
    )


def _irreversible_answer(spellings: list[str], payload: dict) -> tuple[str, str] | None:
    """(decision, reason) for a command that publishes or deletes something remote."""
    if not any(_find_destructive_rule(text, match=_irreversible_rule) for text in spellings):
        return None
    decision, problem = _irreversible_decision(_start_directories(payload)[0])
    if Path(os.path.abspath(__file__)).parents[1].name == ".codex":
        # Codex has no `ask`.
        decision = "warn"
    reason = (
        "This command publishes or deletes something remote, which cannot be undone. Raven asks "
        "first; if the user has not approved it, stop and ask rather than running it another way."
    )
    return decision, f"{reason} {problem}." if problem else reason


def _file_read_answer(spellings: list[str], payload: dict) -> tuple[str, str] | None:
    """(decision, reason) for a command that prints a secret-bearing file.

    The policy is the read guard's. `deny` wins over every other answer.
    """
    start, directory = _start_directories(payload)
    # `iglob` resolves relative patterns against the process, so scan from `start`.
    with suppress(OSError):
        os.chdir(start)
    paths = list(dict.fromkeys(p for text in spellings for p in _printed_paths(text, directory)))
    if not paths:
        return None
    try:
        secrets = _raven_secrets_module()
    except (ImportError, OSError) as error:
        print(f"raven: secret reads are unchecked: {error}", file=sys.stderr)
        return None
    findings = [found for path in paths if (found := secrets.find_secret(path, start))]
    if not findings or not secrets.enabled(start):
        return None
    denied = next((found for found in findings if found.rule is not None), None)
    if denied is not None:
        return "deny", secrets.deny_reason(denied)
    decision = secrets.token_decision(start)
    if Path(os.path.abspath(__file__)).parents[1].name == ".codex":
        # Codex has no `ask`.
        decision = "warn"
    output = secrets.token_file_output(findings[0], decision)["hookSpecificOutput"]
    return decision, output.get("permissionDecisionReason") or output["additionalContext"]


def _answer_without_denying(answers: list[tuple[str, str]]) -> int:
    """Ask if any answer asks, otherwise add every reason to the agent's context."""
    reason = " ".join(text for _, text in answers)
    output = {"hookEventName": "PreToolUse"}
    if any(decision == "ask" for decision, _ in answers):
        output["permissionDecision"] = "ask"
        output["permissionDecisionReason"] = reason
    else:
        output["additionalContext"] = reason
    print(json.dumps({"hookSpecificOutput": output}))
    return 0


def main() -> int:
    """Read the hook payload from stdin; deny, ask about, or warn on the command."""
    payload = _load_payload()
    if payload is None:
        return 0

    command = _extract_command(payload)
    if not command:
        return 0

    # Every rule reasons about the command with data-only heredoc bodies removed.
    # Deny messages still quote the original, so the user sees what they typed.
    # Scanned with continued lines joined, which is how the shell reads them, and
    # line by line, so a misjudged join can only add a denial.
    spellings = list(
        dict.fromkeys(_strip_heredoc_bodies(command, join=join) for join in (True, False))
    )

    # One entry point, so every rule sees every nesting level. The only thing
    # left to decide here is which message the matched rule deserves.
    rule = next((found for text in spellings if (found := _find_destructive_rule(text))), None)
    if rule is None:
        # Before the secret scan, which changes directory.
        irreversible = _irreversible_answer(spellings, payload)
        file_read = _file_read_answer(spellings, payload)
        if file_read is not None and file_read[0] == "deny":
            return _deny(file_read[1], payload)
        answers = [answer for answer in (file_read, irreversible) if answer is not None]
        return _answer_without_denying(answers) if answers else 0
    if rule == _RIPGREP_REPLACE:
        return _deny(_ripgrep_deny_message(command), payload)
    if rule == _PIPE_TO_SHELL:
        return _deny(_pipe_to_shell_deny_message(command), payload)
    if rule == _UNRESOLVABLE_DELETE:
        return _deny(_unresolvable_delete_deny_message(command), payload)
    return _deny(_deny_message(command), payload)


if __name__ == "__main__":
    raise SystemExit(main())
