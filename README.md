# LLM Agent Configuration

My global instructions, settings, skills, hooks, and environment-specific configuration for Claude Code and Codex CLI.

## Installation

Installation requires Python 3, Git, and a clone of this repository. Run the installer from the clone. Choose `pony` for Pony work or `antithesis` for Antithesis work. For example, to install the Pony instructions for all detected harnesses, run

```sh
python install.py --profile pony
```

The installer detects Claude Code from `~/.claude` and Codex CLI from either `~/.codex` or `~/.agents`. Use `--claude`, `--codex`, or both to select harnesses explicitly, including on a fresh machine. Add `--dry-run` to preview an install or uninstall.

On a fresh machine, also install the Pony design and review skills used by both profiles. Follow the installation instructions in [ponylang/llm-skills](https://github.com/ponylang/llm-skills).

Both profiles install the same skills, settings, hooks, and environment files for a given harness. The profile selects the instructions from `profiles/pony/AGENTS.md` or `profiles/antithesis/AGENTS.md`. Each installation includes a copy at `~/.agents/AGENTS.md` where skills can read it from either harness.

| Source in the clone | Claude Code destination | Codex CLI destination |
| --- | --- | --- |
| `profiles/<profile>/AGENTS.md` | `~/.claude/CLAUDE.md` | `~/.codex/AGENTS.md` |
| `skills/<name>/` | `~/.claude/skills/<name>/` | `~/.agents/skills/<name>/` |
| `claude/hooks/` | `~/.claude/hooks/` | |
| `environments/` | `~/.claude/environments/` | |
| `claude/settings.json` | `~/.claude/settings.json` (symlink) | |
| `codex/config.toml` | | `~/.codex/config.toml` (symlink) |

Only the two settings files use symlinks. On Windows, creating those links requires Developer Mode or administrator privileges. The installation filesystem must also support hard links so the installer can publish a new copy without overwriting a file created by another process.

Run one installer at a time. Keep destination directories in place throughout each install or uninstall. When the installer is replacing or removing a symlink, leave that link in place until the command finishes. You can still save settings through an existing link.

If a regular file already occupies a destination on first install, the installer reports it and skips that file. To use the repository version, move your file aside and rerun the installer. Skills from other repositories and files you add inside an installed directory stay in place.

## Updating and editing

After pulling changes, rerun the install command with your profile. If you use only one harness, pass its flag on each run. This refreshes the installed copies and removes files the installer previously copied that are now absent from the repository.

Edit instructions, skills, hooks, and environment files in the clone. The installer copies tracked skill, hook, and environment files from the working tree, including uncommitted edits. Stage new files with `git add` to include them. Edits to installed copies are lost on reinstall. The two profile instruction files are maintained separately. To change a rule for both profiles, edit both files.

When the settings files are linked, changes made through `~/.claude/settings.json` or `~/.codex/config.toml` change the corresponding files in the clone and appear in `git diff`.

All harnesses installed from this repository share one profile. To switch profiles, select all installed harnesses in the same command. For example, to switch both to Antithesis, run

```sh
python install.py --profile antithesis --claude --codex
```

## Migrating from a symlink install

Run `git pull` in the clone you used to install, then rerun the installer with your chosen profile. The pull removes the old top-level `AGENTS.md`, so links to it will be broken until you reinstall. The installer replaces the old instruction, skill, hook, and environment links with copies. If both harnesses are installed, select both when migrating to Antithesis.

Installs dating from when `CLAUDE.md`, `settings.json`, and `hooks/` were at the top of the clone can use the same procedure. If you are moving the clone, uninstall from its original location first, then reinstall from the new location.

If you still have memories under `~/.claude/memory-inbox/`, move them into `~/.agents/memory-inbox/`, keeping their repository subdirectories.

## Uninstalling

Run `python install.py --uninstall` to remove this repository’s installed files and links from all detected harnesses. Use `--claude` or `--codex` to uninstall from one harness. The shared `~/.agents/AGENTS.md` stays until the last harness using it is uninstalled. The installer rejects `--profile` with `--uninstall`.

The installer records which paths it owns in `~/.agent-config-install.sqlite3`. Keep this file between runs so updates and uninstalls can identify those paths. An empty database can remain after the last uninstall. If an install is interrupted just after creating a directory, uninstall can leave that directory empty.

## Environments

Environment-specific configuration lives in `environments/`. A Claude Code `SessionStart` hook in `claude/settings.json` runs `claude/hooks/session-init.py` to detect the platform and inject the right environment file automatically.

To add a new environment, create a file in `environments/` and add a detection rule to `claude/hooks/session-init.py`.

## Hooks

Claude Code context-injection hooks live in `claude/hooks/`. Currently:

- `session-init.py` — Injects platform-specific environment config on all session starts, and re-injects the global instruction file after context compaction. It also runs on every prompt to name the checks to run against a draft reply, reading their names from the `pre-send-checks` block in the instruction file so it can never name a check that isn't there.
