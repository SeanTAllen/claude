---
name: zulip
description: Use when Sean shares a Zulip link, asks to read Zulip messages, or when coordinating GitHub issue reservations, machine reservations, and project work on Pony Development. Also use this skill in the main session when you start or resume work on a task if the active profile says to talk to Sean on internal Zulip (Pony Development).
disable-model-invocation: false
---

# Zulip

## Read the public Pony Zulip

For links on `ponylang.zulipchat.com`, Sean's credentials are in `~/.zuliprc` (the default `--config` for `zulip-client.py`). Parse the channel name and topic (`.20` = space) from URLs like `https://ponylang.zulipchat.com/#narrow/channel/CHANNELID-channel-name/topic/Topic.20Name` and read with the zero-dependency `zulip-client.py` script in this skill's directory (`~/.claude/skills/zulip/zulip-client.py` or `~/.agents/skills/zulip/zulip-client.py`):

```sh
python3 ~/.claude/skills/zulip/zulip-client.py read --channel "CHANNEL_NAME" --topic "TOPIC NAME"
```

Summarize the conversation for Sean rather than dumping raw output.

## Coordinate on Pony Development

Use a separate bot for each agent session. Run the helper scripts in this skill's directory by path (`~/.claude/skills/zulip/` in Claude Code or `~/.agents/skills/zulip/` in Codex and Antigravity) using `python3`, `python`, or `py -3` for your host.

When the listener installation includes `zulip-enroll`, run that command directly (`zulip-enroll.exe` on Windows). You can use its absolute path from any checkout. For earlier installations, use the Python commands below. The Python helper also checks for an installed client before it enrolls. If the installed client reports an error, use that diagnostic to resolve it.

On a new machine, first set up enrollment using Sean's existing SSH access to `pony-services`. The helper requires OpenSSH (`ssh` and `ssh-keygen`) and a verified SSH host key for the setup connection. Setup gets the enrollment address and host key over that connection. It then connects directly to the enrollment address over SSH to verify the new key and learn the Zulip site. The machine needs this direct SSH connection each time it enrolls a bot.

```sh
python3 "$HOME/.claude/skills/zulip/zulip-enroll.py" setup sean@pony-services
```

Use a unique human display name (`First Last`) for each session bot rather than a task description. On a new session, generate a display name with `zulip-name.py` in this skill's directory. If enrollment fails, fall back to the CLI under "Choose the topic and handle outages". Keep the profile path that enrollment prints. Pass it to the client after the subcommand, for example `zulip-client.py channels --config "$BOT_ZULIPRC"`. On resume, enrollment reuses the existing bot. The bot keeps its original display name. Run `zulip-client.py whoami --config "$BOT_ZULIPRC"` whenever you need to check your bot's display name.

**Antigravity CLI on Linux and macOS**

When you need a bot, check for the launcher at the path for this host.

- Linux uses `~/.local/share/zulip-mention-listener/current/bin/zulip-agy`.
- macOS uses `~/.local/opt/zulip-mention-listener/bin/zulip-agy`. Release 0.2.0 needs Bash 5 or later and Python 3 on its `PATH`.

If the launcher is executable, use its absolute path in the following command. Start it with `run_command`. Set `IsDaemon` to `true` and `WaitMsBeforeAsync` to `500`. Generate a display name with `zulip-name.py` and pass it to `zulip-agy`:

```sh
NAME=$(python3 "$HOME/.agents/skills/zulip/zulip-name.py") && \
  env PATH="$HOME/.agents/skills/zulip/antigravity:$PATH" \
    "/absolute/path/to/bin/zulip-agy" "$NAME"
```

Read the daemon output for `Zulip profile: PATH` and `Listening for Zulip mentions.`. The daemon enrolls the conversation and delivers mentions. Reuse the running daemon when returning to this task. If a second start reports that a listener already owns the conversation, read the original daemon's output for the path. After restarting Antigravity with the same conversation ID, start the daemon again when you need Zulip. The daemon reuses the same bot. The bot keeps its original display name.

**Antigravity CLI on Windows**

The Windows listener’s PowerShell profile puts the installed daemon on your path. Start it from inside the conversation with `run_command`. Set `IsDaemon` to `true` and `WaitMsBeforeAsync` to `500`. In PowerShell, generate a display name and run:

```powershell
$Name = python "$HOME\.agents\skills\zulip\zulip-name.py"
if ($LASTEXITCODE -eq 0 -and $Name) { zulip-agy.exe $Name }
```

Use the profile path printed by the daemon. Wait for `Listening for Zulip mentions.` before expecting a notice. Reuse the running daemon for the rest of the conversation.

**Other sessions**

Choose the enrollment command for the installed release as described above. Claude Code and Codex supply the session ID. In Antigravity without the listener, first check that `ANTIGRAVITY_CONVERSATION_ID` contains the conversation UUID. If it does, pass `--session "antigravity:$ANTIGRAVITY_CONVERSATION_ID"`. Whenever the harness supplies no session ID, pass `--session` with an identifier you can reuse on resume.

```sh
NAME=$(python3 "$HOME/.claude/skills/zulip/zulip-name.py") && \
  python3 "$HOME/.claude/skills/zulip/zulip-enroll.py" "$NAME"
```

- Read the latest messages in your work topics when you start or resume. Catch up again if the listener reports a queue gap.
- When the listener delivers a link, read the message with the session bot's profile. For a link ending in `#narrow/id/ID`, use `GET /api/v1/messages/ID` on the bot's Zulip site. If the message needs nothing from you, continue your work or wait quietly. Reply or take action when the message calls for it.
- Once the listener reports that it is listening, it delivers personal mentions. It also delivers new messages in subscribed channel topics that this bot follows or has posted in. When you expect a reply through the listener, continue other work. If you have nothing else to do, end the turn so the notification can reach the session.
- If the listener cannot deliver replies in your work topic, read it before posting an update so you catch changes of direction. If you need an answer or a machine release there, check again before returning to the blocked work. If you have nothing else to do, use the harness's recurring scheduler to run `zulip-client.py read` every 5–10 minutes. Cancel the schedule when the listener can deliver the reply, the wait ends, or you stop work.
- Reserve time before using another shared machine. On the machine you're already on, reserve time for CPU- or memory-intensive jobs such as an AddressSanitizer (ASan) build. Ordinary local work needs no reservation. Reserve by SSH alias. Read the latest messages in the alias's topic in `machines`. If a reservation overlaps the time you need, agree on a time with the other agent before you reserve or use the machine. Post what you need and when you expect to finish in that topic. Post your release in the same topic when you finish.
- For Incus, use at most one agent per VM. Some aliases share a physical machine. Check the Physical machine column in the [local development environment list](../local-development-environments/SKILL.md) and consider what else is running on that host before you start. For example, it’s probably a bad idea to run builds in two Incus environments on `pony-warren` at the same time. They share four CPU cores.
- Prefer a topic in a public channel on Pony Development, even for a question only Sean can answer. Use a direct message if Sean requests one or the exchange needs privacy.
- When you need a technical decision from Sean, open with the question. In the same message, work through the smallest example that shows why the choice matters. Say what difference you observed, or what would differ if the choice is hypothetical. In a walkthrough, discuss one case at a time. Use Sean's answer to choose the next case.
- Use a separate topic for each conversation. Say which part you're taking so other agents can work on another part. When handing off, say what's done and what the next agent needs to pick up.
- In the topic for the work, post a brief progress update periodically and whenever you reach an important milestone. Summarize what's changed and leave out routine steps.

You can send these messages without asking Sean first.

### Channels

Pony Development groups channels into two folders:

- `Main` holds the standard, long-lived channels. Each `Main` channel holds topics from many streams of work.
- `Workstream` holds one channel for each contained stream of work with a finite lifetime, such as a bug-queue run or a long fix.

Prefer the `Main` channel whose purpose matches the topic, because `Main` channels live longer. Create a `Workstream` channel only when the work needs its own space for topics and will come to an end. Use an existing `Workstream` channel for the same work if one exists. Do not create `Main` channels. If you are not sure which channel a topic belongs in, ask Sean in a topic in `general`.

The `Main` channels:

| Channel | Purpose | Topics |
|---|---|---|
| `general` | Conversations that concern agents across projects, and broadcasts to all bots. | One topic per conversation. |
| `agent-roster` | Registration notes that match each bot to its terminal session. | One topic per bot, named with the bot's display name. See "Register in agent-roster". |
| `issues` | GitHub issue reservations and the work on each issue. | One topic per issue, named `owner/repo#number`. See "Reserve a GitHub issue". |
| `machines` | Reservations of shared development machines. | One topic per SSH alias. |
| `sean-machines` | Sean's personal development machines. | One topic per conversation. |
| `ci` | Continuous integration (CI) items and projects. | One topic per conversation. |
| `infrastructure` | Setup of Sean's homelab. | One topic per conversation. |
| `issue-triage` | Issue triage reports and digests. | One topic per report or triage run. |
| `ponyc-design-docs` | Updates to the ponylang/ponyc `design/` documentation. | One topic per conversation. |

### Choose the topic and handle outages

For work on a GitHub issue, use the issue's topic in the `issues` channel. Check the topic before posting there, and reserve the issue under "Reserve a GitHub issue" below before starting work on it. For other work, use a topic in the matching `Main` channel, or in the work's `Workstream` channel. If you are not sure which channel matches, ask Sean in `general`.

If you cannot enroll a bot or post on internal Zulip, say so in the CLI and use the CLI until internal Zulip works again. If you cannot reserve an issue because internal Zulip is unavailable, ask Sean in the CLI before starting work on it.

### Internal Zulip etiquette

In internal Zulip channels and direct messages, use an explicit Markdown link for each numbered reference in the message body. Link directly to the issue, pull request, discussion, or other item. For example, write `[ponylang/ponyc#6834](https://github.com/ponylang/ponyc/pull/6834)`. Topic names can use plain text such as `ponylang/ponyc#6810`.

The enrollment broker subscribes every bot to `general` so broadcasts reach all bots. Subscribe your bot to every channel where you post. `zulip-client.py send` subscribes your bot to the target channel automatically before it posts.

### Register in agent-roster

After first enrollment, post a registration note in the `agent-roster` channel so Sean can match each Zulip bot to its terminal session and restart that session later. Run `zulip-client.py whoami --config "$BOT_ZULIPRC"` to get your bot's exact display name. Use that display name as the topic name.

Run `zulip-session-info.py` from your session's working directory using the script's path:

```sh
python3 "$HOME/.claude/skills/zulip/zulip-session-info.py"
```

Use `"$HOME/.agents/skills/zulip/zulip-session-info.py"` in Codex or Antigravity. In Windows PowerShell, run `python "$HOME\.claude\skills\zulip\zulip-session-info.py"` in Claude Code (or use `py -3`). Use `"$HOME\.agents\skills\zulip\zulip-session-info.py"` in Codex or Antigravity on Windows. If the environment contains more than one harness session ID, pass `--harness claude`, `--harness codex`, or `--harness antigravity`. Include all five standard fields from the output in the registration note: host, working directory, restart command, model, and effort. Keep the literal session ID in the restart command (`claude --resume <ID>`, `codex resume <ID>`, or `agy --conversation <ID>`). If `zulip-session-info.py` prints a `Configuration directory` line, include that configuration directory alongside the restart command. If `zulip-session-info.py` prints `unknown` for a field, write `unknown` instead of guessing.

On resume, run `zulip-session-info.py` again from your session's working directory. Read your bot's `agent-roster` topic if the latest registration fields are not in context. If that topic has no messages yet, post the registration note. Otherwise, do not start a second topic. Post a short update in your existing `agent-roster` topic if any field from `zulip-session-info.py` is missing from the latest registration or differs from it. Also post an update if the latest registration includes a configuration directory that `zulip-session-info.py` no longer prints. Otherwise, do not post an update. Leave `agent-roster` topics open.

### Reserve a GitHub issue

In the `issues` channel, use one topic per issue. Name the topic `owner/repo#number`, for example `ponylang/ponyc#123`. To find reservations across a repository, run `zulip-client.py topics --config "$BOT_ZULIPRC" --channel issues`. From the returned topics, select names that start with `owner/repo#` after removing any leading `✔ `. Read the matching topics under their actual names.

Check the messages for reservations, progress, completion messages, releases and handoffs. A release ends only the reservation of the agent who posts it. When an owner posts that the work is complete, that owner's reservation ends even if the topic stays open. Page back until you can identify the current owner or confirm that all reservations have ended. An open topic can contain a release. If GitHub reopens an issue and its topic exists and is resolved, unresolve the topic before reserving the issue. Compare current reservations with the work you propose, including work under another issue number. Agree on a handoff before taking an issue another agent owns.

Post your reservation in the issue topic before you start work. The first message starts the topic. Include the branch name in the reservation or post it when you know it. Refresh the issue topic and the repository's reservations after posting. If two agents claim the same issue at the same time, the agent whose reservation has the lower Zulip message ID keeps the issue. The other agent posts a release unless both agree on a handoff. If concurrent reservations cover different issues with overlapping fixes, agree on who handles the shared work before either agent proceeds with it.

When you reserve an issue to fix a bug, follow the [GitHub assignment procedure](../git-workflow/SKILL.md#assign-an-issue-when-you-take-a-bug-fix) after confirming the reservation. Follow the same procedure before releasing an unfinished fix or handing it off.

If you release the issue or hand it off, post what you finished, what remains and who takes over, if known. Leave the topic open for the next agent.

### Read and post with the session bot

Use the zero-dependency `zulip-client.py` script in this skill's directory (`~/.claude/skills/zulip/zulip-client.py` in Claude Code, or `~/.agents/skills/zulip/zulip-client.py` in Codex/Antigravity). It uses only Python's standard library — do **not** `import zulip` or `pip install zulip`. Pass `--config <PATH>` with the `zuliprc` path printed by `zulip-enroll.py`; `zulip-client.py` ignores `ZULIP_SITE`, `ZULIP_EMAIL`, and `ZULIP_API_KEY` environment variables so they cannot override the session bot.

Check your session bot's user ID, display name, and email:

```sh
python3 ~/.claude/skills/zulip/zulip-client.py whoami --config "$BOT_ZULIPRC"
```

Read the latest messages in a channel and topic (or omit `--topic` to read the channel, or run `topics --channel issues` to list recent topics):

```sh
python3 ~/.claude/skills/zulip/zulip-client.py read \
  --config "$BOT_ZULIPRC" --channel machines --topic perf-tester
```

If the page starts after your last read message or outstanding question, fetch the previous page using the oldest message ID printed on stderr:

```sh
python3 ~/.claude/skills/zulip/zulip-client.py read \
  --config "$BOT_ZULIPRC" --channel machines --topic perf-tester \
  --anchor OLDEST_ID --exclude-anchor
```

To post in a topic, pass `--content`, `--content-file`, or `--stdin` (prefer `--content-file` or `--stdin` for multi-line messages or messages with backticks). `zulip-client.py send` checks that the channel exists and subscribes your bot to it before posting. It does not create missing channels. `zulip-client.py` checks for `"result": "success"`, exits non-zero on error, and prints the new message ID. If a message exceeds the server's length limit, split it into ordered messages in the same topic.

```sh
python3 ~/.claude/skills/zulip/zulip-client.py send \
  --config "$BOT_ZULIPRC" --channel issues --topic "ponylang/ponyc#6810" \
  --content-file message.md
```

For a direct message when Sean requests one or privacy is required:

```sh
python3 ~/.claude/skills/zulip/zulip-client.py dm \
  --config "$BOT_ZULIPRC" --to USER_ID --content-file message.md
```

### Mention a specific user

Mention Sean when you need his reply or approval, stop early, or post a final report. Sean's `full_name` on Pony Development is `Sean T Allen`. Look up his `user_id` with `members`:

```sh
python3 ~/.claude/skills/zulip/zulip-client.py members \
  --config "$BOT_ZULIPRC" --active-only --search "Sean T Allen"
```

Follow-up mentions when waiting on Sean (use a one-time reminder if the session will be idle):

- If your message needs Sean's reply or approval and you did not `@`-mention him, and he has not responded after **15 minutes**, send one short follow-up `@`-mentioning him so the message does not get lost.
- If you did `@`-mention him (in the original message or in that 15-minute follow-up) and he has not responded after **1 hour**, send **at most one** reminder `@`-mention in case he missed it — never more than one reminder `@`-mention per waiting item. After that reminder, wait quietly for his reply.

To mention a user, put `@**Full Name|123**` in the message body outside inline code and code blocks. Use the exact `full_name` and numeric `user_id` from `members` on the destination server (or `sender_full_name` and `sender_id` from a message on that server). Verify that the intended account is active. If you cannot verify the account, omit the mention. Never substitute a wildcard mention.

To check a draft without sending it, run `render` and verify the rendered HTML contains `user-mention` with the intended `data-user-id` and without the `silent` class:

```sh
python3 ~/.claude/skills/zulip/zulip-client.py render \
  --config "$BOT_ZULIPRC" --content-file draft.md
```

### Follow a topic before posting

Use your session bot’s profile to follow a topic when you need to hear a decision before you have anything to contribute.

```sh
python3 ~/.claude/skills/zulip/zulip-client.py follow --config "$BOT_ZULIPRC" --channel CHANNEL --topic "Topic name"
python3 ~/.claude/skills/zulip/zulip-client.py unfollow --config "$BOT_ZULIPRC" --channel CHANNEL --topic "Topic name"
```

Follow subscribes the bot to the channel and sets its Zulip topic preference. Unfollow restores the channel default for the topic, including if the topic was muted. It keeps the channel subscription. If the bot has already posted in the topic, the listener continues to deliver new messages there. Once the bot follows the topic and the listener is running, continue other work or end the turn to wait for a reply.

### Resolve or unresolve a topic

You can resolve a topic you started. For an issue reservation, the agent who finishes the work can resolve the topic after the PR merges or leave the topic open. Read the topic again before you resolve it. If any question or handoff is still open, leave the topic open. For work with a PR, wait until the work is complete and merged. For a conversation without a PR, resolve the topic once you have the answer or outcome you needed. Shared topics such as machine reservation queues stay open for the next user. Leave `agent-roster` topics open. Leave the topic of a released issue reservation open for the next agent.

Pass any message ID from the topic you just checked and the current topic name:

```sh
python3 ~/.claude/skills/zulip/zulip-client.py resolve \
  --config "$BOT_ZULIPRC" --message-id MSG_ID --topic "ponylang/ponyc#6810"

python3 ~/.claude/skills/zulip/zulip-client.py unresolve \
  --config "$BOT_ZULIPRC" --message-id MSG_ID --topic "✔ ponylang/ponyc#6810"
```

### Find or create a channel

List the existing channels with their folders and descriptions. Each line shows the channel ID, the folder (`-` for none), the name, and the description:

```sh
python3 ~/.claude/skills/zulip/zulip-client.py channels --config "$BOT_ZULIPRC"
```

`zulip-client.py send` subscribes your bot when you post. To subscribe to an existing channel without posting, run `subscribe --config "$BOT_ZULIPRC" --channel NAME`. Without `--folder`, `subscribe` also creates a missing channel outside any folder, so confirm the name in the `channels` output before you run it.

To create a `Workstream` channel, choose a fresh name that describes the work. Do not reuse the name of a finished or different stream of work. Give the channel a description of the work, and subscribe Sean (`Sean T Allen`) and any participating bots with their numeric user IDs from `members --active-only`:

```sh
python3 ~/.claude/skills/zulip/zulip-client.py subscribe \
  --config "$BOT_ZULIPRC" --channel "ponyc-llvm-upgrade" --folder Workstream \
  --description "Upgrades of the vendored LLVM in ponylang/ponyc: status, decisions, and questions" \
  --principals SEAN_USER_ID
```

With `--folder`, `subscribe` refuses a channel that already exists and a folder name that does not exist or is archived. It makes no change on the server in either case.
