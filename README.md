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
| `claude/settings.json` | `~/.claude/settings.json` (copy of the committed file) | | |
| `codex/config.toml` | | `~/.codex/config.toml` (copy of the committed file) | |
| `antigravity/skills.json` | | | `~/.gemini/config/skills.json` |
| `antigravity/settings.json` | | | `~/.gemini/antigravity-cli/settings.json` (merged by key) |

The personal installer copies the Antigravity skills manifest. Antigravity uses the manifest to load skills from the entire `~/.agents/skills/` directory, including public and personal skills.

When you select Antigravity, either profile sets `toolPermission` to `"always-proceed"` and `allowNonWorkspaceAccess` to `true`. These preferences let `agy` run tools without asking for approval and access files outside the workspace. The installer preserves other preferences, including the machine's `trustedWorkspaces`.

For profiles larger than 24,000 bytes, the installer splits the instructions at level-two headings. It puts the first part in `~/.gemini/AGENTS.md` and the rest in numbered rules, starting with `~/.gemini/config/rules/agent-profile-002.md`. Each file must fit within 24,000 bytes, including the `always_on` header on each numbered rule. If a section is too large, add a level-two heading and rerun the installer.

To check the Antigravity installation, start `agy` in a project directory and enter `/skills`. Look for `pony-ref` from the public repository and `git-workflow` from this repository.

The installer creates regular files for Claude Code and Codex CLI settings. The filesystem must support hard links so the installer can publish a new file without overwriting a file another process created there.

Run one installer at a time. Keep destination directories and legacy links in place until the command finishes. Pause settings edits, including changes saved by the harness, during install and uninstall.

Save any pending Antigravity preference changes before running the installer. Wait until the command finishes before editing `~/.gemini/antigravity-cli/settings.json` again. If an install or uninstall stops partway through, rerun the same command before editing that file or moving a destination directory.

If a regular file already occupies a destination on first install, the installer reports it and skips that file, except for Claude, Codex, and Antigravity settings. It backs up differing Claude and Codex settings before adopting them. It merges Antigravity preferences by key. It skips an existing Antigravity skills manifest. To use the repository version, move your file aside and rerun the installer. Skills from other repositories and files you add inside an installed directory stay in place.

## Updating and editing

When updating, pull and install `ponylang/llm-skills` first. Use the same public installer flags you used for installation, including `--codex` for Antigravity. Then pull this repository and rerun its install command with your profile. If you use only one harness, pass its flag on each run. This refreshes the installed copies and removes files the installer previously copied that are now absent from the repository.

Edit instructions, skills, hooks, and environment files in the clone. The installer copies tracked skill, hook, and environment files from the working tree, including uncommitted edits. Stage new files with `git add` to include them. Edits to installed copies are lost on reinstall. Edit a shared procedure in the skill that owns it. If a rule is written directly in both profiles and applies to both, edit both profile files.

Each install writes the exact bytes committed at `HEAD:claude/settings.json` and `HEAD:codex/config.toml` for the selected harnesses. A reinstall resets local edits, including project trust entries added by Codex. To keep an edit, bring it into the corresponding repository file and commit it before reinstalling.

To change an Antigravity preference across machines, edit `antigravity/settings.json` in the clone. Each Antigravity install reapplies the preferences in that file. If you edited a managed preference locally, the installer saves your local value before reapplying the repository value. If you remove a preference from the clone, the next install restores it on the same terms as an uninstall.

All harnesses installed from this repository share one profile. To switch profiles, select all installed harnesses in the same command. For example, to switch all three to Antithesis, run

```sh
python install.py --profile antithesis --claude --codex --antigravity
```

## Migrating from a symlink install

Follow [the update order](#updating-and-editing). Update the public skills first, then pull and reinstall from the personal configuration clone you used for the original installation. The pull removes the old top-level `AGENTS.md`, so links to it will be broken until you reinstall. The installer replaces the old instruction, skill, hook, and environment links with copies. Select all installed harnesses when migrating to Antithesis.

Run the personal installer from its original checkout before you move that directory. It replaces its settings links with regular files. On first install, the installer backs up an existing regular settings file or the contents of a readable installer link if the bytes differ from the committed file. Later installs reset local edits without creating another backup. The backup name starts with `settings.json.pre-install-` or `config.toml.pre-install-`. The installer prints the full path. A dangling installer link has no contents to back up. After migration you can move the checkout.

Installs dating from when `CLAUDE.md`, `settings.json`, and `hooks/` were at the top of the clone can use the same procedure.

If you still have memories under `~/.claude/memory-inbox/`, move them into `~/.agents/memory-inbox/`, keeping their repository subdirectories.

## Uninstalling

Run `python install.py --uninstall` to remove this repository’s installed assets from all detected harnesses. Uninstall preserves pre-existing regular settings files, settings migrated from readable links, and migration backups. It removes a fresh settings file only if it still contains the last installed defaults and has the file identity and modification time recorded at installation. To uninstall from one harness, pass `--claude`, `--codex`, or `--antigravity`. The installer rejects `--profile` with `--uninstall`.

The shared `~/.agents/AGENTS.md` stays until you uninstall the last harness. If you installed both Codex and Antigravity, you can uninstall either and keep the personal skills in `~/.agents/skills/` for the other. Uninstalling Antigravity removes its installed profile, modular rules, and skills manifest.

For each Antigravity preference that still has its last installed value, uninstall restores the last local value or removes the preference if it was absent locally. Uninstall preserves edits you made after the last install.

If uninstall removes the last preference from a file the installer created, it removes the file only if its identity and last modification time still match the installer's records. If you restore that file from a backup and preserve both, uninstall removes the restored file when it removes the last preference. Uninstall keeps a file that already contains an empty JSON object (`{}`). It also removes `~/.gemini/antigravity-cli/` if the installer created that directory and it is empty.

The public installer manages its own skill files. Run `python install.py --uninstall --codex` from the `llm-skills` clone when you want to remove the public skills for both Codex and Antigravity.

The installer records which paths it owns in `~/.agent-config-install.sqlite3`. For Antigravity preferences, it saves local values only for the keys it manages. Keep the database between runs so the installer can identify its paths and restore those values. An empty database can remain after the last uninstall. If an install is interrupted just after creating a directory, uninstall can leave that directory empty.

## Environments

Environment-specific configuration lives in `environments/`. A Claude Code `SessionStart` hook in `claude/settings.json` runs `claude/hooks/session-init.py` to detect the platform and inject the right environment file automatically.

To add a new environment, create a file in `environments/` and add a detection rule to `claude/hooks/session-init.py`.

## Hooks

Claude Code context-injection hooks live in `claude/hooks/`. Currently:

- `session-init.py` — Injects platform-specific environment config on all session starts.
