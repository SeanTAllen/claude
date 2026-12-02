# LLM Agent Configuration

My global instructions, settings, skills, hooks, and environment-specific configuration for Claude Code, Codex CLI, and Antigravity CLI.

## Installation

Installation requires Python 3, Git, and a clone of this repository. Both profiles also require the public skills from [ponylang/llm-skills](https://github.com/ponylang/llm-skills).

First run the public installer from the `llm-skills` clone. For Codex CLI or Antigravity CLI, run `python install.py --codex`. This installs the public skills in `~/.agents/skills/`, including on a machine where Antigravity is your only harness. If you also use Claude Code, add `--claude`. For Claude Code alone, use `--claude`.

Then run the personal installer from this repository. Choose `pony` for Pony work or `antithesis` for Antithesis work. To install the Pony profile for all detected harnesses, run

```sh
python install.py --profile pony
```

Use `--claude`, `--codex`, or `--antigravity` in any combination to select harnesses explicitly, including on a fresh machine. For Antigravity alone, run `python install.py --profile pony --antigravity`. Add `--dry-run` to preview an install, update, or uninstall.

By default, the installer detects Claude Code from `~/.claude`, Codex CLI from `~/.codex`, and Antigravity CLI from `~/.gemini/antigravity-cli` or a recorded Antigravity install. On machines with an older Codex setup, `~/.agents` alone is enough to select Codex if the installer finds no Antigravity install.

Both profiles install the same skills, settings, hooks, and environment files for a given harness. The profile selects the instructions from `profiles/pony/AGENTS.md` or `profiles/antithesis/AGENTS.md`. Each installation includes a copy at `~/.agents/AGENTS.md` where skills can read it from any harness.

| Source in the clone | Claude Code destination | Codex CLI destination | Antigravity CLI destination |
| --- | --- | --- | --- |
| `profiles/<profile>/AGENTS.md` | `~/.claude/CLAUDE.md` | `~/.codex/AGENTS.md` | `~/.gemini/AGENTS.md` and modular rules for long profiles |
| `skills/<name>/` | `~/.claude/skills/<name>/` | `~/.agents/skills/<name>/` | `~/.agents/skills/<name>/` |
| `claude/hooks/` | `~/.claude/hooks/` | | |
| `environments/` | `~/.claude/environments/` | | |
| `claude/settings.json` | `~/.claude/settings.json` (symlink) | | |
| `codex/config.toml` | | `~/.codex/config.toml` (symlink) | |
| `antigravity/skills.json` | | | `~/.gemini/config/skills.json` |

The personal installer copies the Antigravity skills manifest. Antigravity uses the manifest to load skills from the entire `~/.agents/skills/` directory, including public and personal skills. Keep Antigravity settings, including `trustedWorkspaces`, local to each machine.

For profiles larger than 24,000 bytes, the installer splits the instructions at level-two headings. It puts the first part in `~/.gemini/AGENTS.md` and the rest in numbered rules, starting with `~/.gemini/config/rules/agent-profile-002.md`. Each file must fit within 24,000 bytes, including the `always_on` header on each numbered rule. If a section is too large, add a level-two heading and rerun the installer.

To check the Antigravity installation, start `agy` in a project directory and enter `/skills`. Look for `pony-ref` from the public repository and `git-workflow` from this repository.

Only the two settings files use symlinks. On Windows, creating those links requires Developer Mode or administrator privileges. The installation filesystem must also support hard links so the installer can publish a new copy without overwriting a file created by another process.

Run one installer at a time. Keep destination directories in place throughout each install or uninstall. When the installer is replacing or removing a symlink, leave that link in place until the command finishes. You can still save settings through an existing link.

If a regular file already occupies a destination on first install, the installer reports it and skips that file. This includes an existing Antigravity skills manifest. To use the repository version, move your file aside and rerun the installer. Skills from other repositories and files you add inside an installed directory stay in place.

## Updating and editing

When updating, pull and install `ponylang/llm-skills` first. Use the same public installer flags you used for installation, including `--codex` for Antigravity. Then pull this repository and rerun its install command with your profile. If you use only one harness, pass its flag on each run. This refreshes the installed copies and removes files the installer previously copied that are now absent from the repository.

Edit instructions, skills, hooks, and environment files in the clone. The installer copies tracked skill, hook, and environment files from the working tree, including uncommitted edits. Stage new files with `git add` to include them. Edits to installed copies are lost on reinstall. Edit a shared procedure in the skill that owns it. If a rule is written directly in both profiles and applies to both, edit both profile files.

When the settings files are linked, changes made through `~/.claude/settings.json` or `~/.codex/config.toml` change the corresponding files in the clone and appear in `git diff`.

All harnesses installed from this repository share one profile. To switch profiles, select all installed harnesses in the same command. For example, to switch all three to Antithesis, run

```sh
python install.py --profile antithesis --claude --codex --antigravity
```

## Migrating from a symlink install

Follow [the update order](#updating-and-editing). Update the public skills first, then pull and reinstall from the personal configuration clone you used for the original installation. The pull removes the old top-level `AGENTS.md`, so links to it will be broken until you reinstall. The installer replaces the old instruction, skill, hook, and environment links with copies. Select all installed harnesses when migrating to Antithesis.

Installs dating from when `CLAUDE.md`, `settings.json`, and `hooks/` were at the top of the clone can use the same procedure. If you are moving the clone, uninstall from its original location first, then reinstall from the new location.

If you still have memories under `~/.claude/memory-inbox/`, move them into `~/.agents/memory-inbox/`, keeping their repository subdirectories.

## Uninstalling

Run `python install.py --uninstall` to remove this repository’s installed files and links from all detected harnesses. To uninstall from one harness, pass `--claude`, `--codex`, or `--antigravity`. The installer rejects `--profile` with `--uninstall`.

The shared `~/.agents/AGENTS.md` stays until you uninstall the last harness. If you installed both Codex and Antigravity, you can uninstall either and keep the personal skills in `~/.agents/skills/` for the other. Uninstalling Antigravity removes its installed profile, modular rules, and skills manifest.

The public installer manages its own skill files. Run `python install.py --uninstall --codex` from the `llm-skills` clone when you want to remove the public skills for both Codex and Antigravity.

The installer records which paths it owns in `~/.agent-config-install.sqlite3`. Keep this file between runs so updates and uninstalls can identify those paths. An empty database can remain after the last uninstall. If an install is interrupted just after creating a directory, uninstall can leave that directory empty.

## Environments

Environment-specific configuration lives in `environments/`. A Claude Code `SessionStart` hook in `claude/settings.json` runs `claude/hooks/session-init.py` to detect the platform and inject the right environment file automatically.

To add a new environment, create a file in `environments/` and add a detection rule to `claude/hooks/session-init.py`.

## Hooks

Claude Code context-injection hooks live in `claude/hooks/`. Currently:

- `session-init.py` — Injects platform-specific environment config on all session starts, and re-injects the global instruction file after context compaction. It also runs on every prompt to name the checks to run against a draft reply, reading their names from the `pre-send-checks` block in the instruction file so it can never name a check that isn't there.
