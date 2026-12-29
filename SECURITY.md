# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability in Raven, please report it privately rather than opening a public issue.

**Email:** 536+jpease@users.noreply.github.com

Please include:
- A description of the vulnerability and its potential impact
- Steps to reproduce
- Any suggested mitigations

You can expect an initial response within 5 business days. Raven has no tagged releases; if the vulnerability is confirmed, the maintainer will fix it on `main` before public disclosure.

## Scope

Raven is a template installer and guidance library. Security-relevant areas include:

- `scripts/raven_lib/` — file copy, managed block upgrade, git hook installation, and symlink operations
- `common/.claude/hooks/raven-pre-bash-guard.py` — shell command interception
- `common/.claude/hooks/raven-pre-edit-guard.py` — file edit interception
- `common/.claude/hooks/raven-pre-read-secret-guard.py` — secret file read interception
- `common/.raven/git-hooks/lib/raven_secrets.py` — secret paths and exemptions, shared by the read and shell guards
- `common/.raven/git-hooks/` — commit and push gates installed into destination repositories

## Out of Scope

- Vulnerabilities in third-party tools that Raven templates reference (language servers, MCP bridges, etc.)
- Issues arising from user-modified template content
