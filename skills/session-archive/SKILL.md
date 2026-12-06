---
name: session-archive
description: Save a native Claude Code, Codex, or Antigravity CLI session by UUID to Sean's private archive, list saved sessions, or restore one to resume with the same CLI.
---

Use Python 3.11 or later. Run `python3 <skill-directory>/session-archive` with one of these commands. On Windows use `py -3`.

- `save <uuid>` snapshots the session and pushes it. For “save this session”, use the current CLI's `CLAUDE_CODE_SESSION_ID`, `CODEX_THREAD_ID`, or `ANTIGRAVITY_CONVERSATION_ID`. If the ID is unavailable, ask for it. A named ID takes precedence over the current session.
- `list` shows each archived UUID, CLI, and revision.
- `restore <uuid>` installs the saved files and prints the native command with the recorded model and effort. Give Sean the command to run from his checkout. A restored Claude Code conversation requires Claude Code 2.1.223 or later when the checkout path changes.

Set `SESSION_ARCHIVE_REMOTE` to the private repository's github.com SSH or HTTPS clone URL. GitHub access requires Git and an authenticated `gh`. Archive readers can see the original messages and tool results, including any code or secrets those records contain. For a local archive, use the path of a bare Git repository.

Save between tool operations. If the session changes during capture, retry after the current operation finishes. If the history omits a setting or the user changed it since the last turn, pass the source session's `--model` and `--effort` to save. Use the source CLI's selected values. Antigravity's status line exposes the model and effort. Use `--effort model-default` only if the model has no configurable effort. If the destination CLI does not offer the selected model or effort, tell Sean before continuing.

Use the same checkout and absolute paths when possible. Conversation records and saved tool results can refer to paths on the source machine. Install the CLI, credentials, plugins, and project files separately. Initialize the destination CLI once before restoring native index records. Codex compressed rollouts require `zstd` on the source. A conflicting local history requires a fresh destination profile. For Claude Code set `CLAUDE_CONFIG_DIR` to a separate profile for both restore and resume. For Codex use `CODEX_HOME` and a separate SQLite home if configured. For Antigravity use a separate OS account. Sign in there before restoring.
