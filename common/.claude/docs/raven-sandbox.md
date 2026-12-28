# Claude Code Sandbox

Raven's guard hooks and permission rules judge a tool call before it runs. The [Claude Code sandbox](https://code.claude.com/docs/en/sandboxing.md) is the layer that limits what a running shell command can reach: the operating system restricts the files and hosts open to it and to every program it starts. Raven does not configure it, so it is off unless you turn it on. It runs on macOS, Linux and WSL2.

## Limits

- Anthropic states that the sandbox is not a security boundary. Whoever chooses the commands, such as a malicious repository, can get around it. Use a container or virtual machine to contain Claude Code itself.
- Sandboxed commands can read most of your files by default. Claude Code 2.1.341 and later hide [some credential locations](https://code.claude.com/docs/en/sandbox-reference.md#credentials-hidden-by-default), such as `~/.ssh` and `~/.aws`. A project `.env`, `~/.npmrc`, `~/.kube/config` and exported variables stay readable.
- It covers Bash, PowerShell and Monitor commands. The Read tool, hooks and local MCP servers run outside it. Raven's `raven-pre-read-secret-guard.py` covers the Read tool for secret-bearing paths.
- Claude can ask to rerun a command unsandboxed, and auto or `bypassPermissions` mode can approve that with no prompt. `allowUnsandboxedCommands: false` turns the retry off. `excludedCommands` entries still run outside.
- When the sandbox cannot start, commands run unsandboxed unless `failIfUnavailable` is `true`.

## Protecting Secret Files

Put these in your user settings, `~/.claude/settings.json`, adjusting the paths:

```json
{
  "sandbox": {
    "enabled": true,
    "failIfUnavailable": true,
    "allowUnsandboxedCommands": false,
    "filesystem": { "denyRead": ["~/<projects-dir>/**/.env"] },
    "credentials": {
      "files": [{ "path": "~/.npmrc", "mode": "deny" }],
      "envVars": [{ "name": "GITHUB_TOKEN", "mode": "deny" }]
    }
  }
}
```

`filesystem.denyRead` and `credentials.files` both block a sandboxed read, and `credentials.envVars` removes a variable. Commands that need a denied secret, such as an authenticated `npm` call, then fail.

- Use `~/` or absolute paths. In user settings a relative path resolves under `~/.claude`.
- Linux and WSL2 support fewer wildcard shapes, and there your working directory stays readable when it sits at or inside a denied directory. See the [path rules](https://code.claude.com/docs/en/settings-reference.md#sandbox-path-prefixes).

## Permission Prompts

Neither setting brought back a prompt on recursive search. Tested on Claude Code 2.1.352, macOS, `claude -p` in Manual mode, with fake secrets and `grep -r` from the project root:

| Configuration | Search prompted | Root and nested `.env` |
| --- | --- | --- |
| no sandbox, no rules | no | both read |
| `Read(.env)` deny rule, no sandbox | no | both read |
| sandbox, no deny entries | no | both read |
| sandbox with `denyRead` or `credentials.files` | no | both blocked |
| sandbox with `Read(.env)` deny rule | no | only the root one blocked |

The blocked files fail with `Operation not permitted` and the search prints its other matches. The rows with a deny entry gave the same result with auto-allow on and off. As a control, `cat .env` under the `Read(.env)` rule was refused.

The test passed settings with `--settings` and absolute paths. Interactive sessions, Linux, WSL2 and the `~/` spellings above were not tested. A `Read` deny rule did not protect the nested file from a search, so list secret paths in the sandbox settings themselves.
