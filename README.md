# LLM agent configuration

My instructions, settings, and skills for Claude Code, Codex CLI, and Antigravity CLI.

## Install

Use Python 3. To update an existing installation, pull the latest changes in both repositories and follow the same steps.

1. Install the [public Pony skills](https://github.com/ponylang/llm-skills#installation). If you use Antigravity, create the `~/.agents` directory first. The public installer then copies skills to `~/.agents/skills`, where Antigravity reads them.
2. From a Git clone of this repository, run the command for your profile.

   | Profile | Command |
   | --- | --- |
   | Pony | `python install.py --profile pony` |
   | Antithesis | `python install.py --profile antithesis` |

The installer configures the tools it detects. To select tools yourself, add `--claude`, `--codex`, or `--antigravity` to your command.

Each install replaces the settings for the selected Claude Code and Codex tools with the committed files. To keep a local change, commit it in this repository before you install. Both profiles allow Antigravity to run tools without approval and access files outside the workspace.
