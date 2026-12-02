---
name: zulip
description: Use when Sean shares a Zulip link, asks to read Zulip messages, or when coordinating GitHub issue reservations, machine reservations, and project work on Pony Development. Also use this skill in the main session when you start or resume work on a task if the active profile says to talk to Sean on internal Zulip (Pony Development).
disable-model-invocation: false
---

# Zulip

## Read the public Pony Zulip

For links on `ponylang.zulipchat.com`, Sean's credentials are in `~/.zuliprc`. Parse and use with curl:

```bash
EMAIL=$(grep '^email' ~/.zuliprc | cut -d= -f2); KEY=$(grep '^key' ~/.zuliprc | cut -d= -f2); SITE=$(grep '^site' ~/.zuliprc | cut -d= -f2); curl -s -u "$EMAIL:$KEY" "$SITE/api/v1/messages?anchor=newest&num_before=50&num_after=0&narrow=$(python3 -c 'import json,urllib.parse; print(urllib.parse.quote(json.dumps([{"operator":"channel","operand":"CHANNEL_NAME"},{"operator":"topic","operand":"TOPIC NAME"}])))')"
```

Sean provides URLs like: https://ponylang.zulipchat.com/#narrow/channel/CHANNELID-channel-name/topic/Topic.20Name

Parse these to extract the channel name and topic (.20 = space), then substitute into the API call above.

The response is JSON with a messages array. Each message has sender_full_name, content (HTML), and timestamp. Summarize the conversation for Sean rather than dumping raw JSON.

## Coordinate on Pony Development

Use a separate bot for each agent session. Run these commands from the directory containing this skill's `SKILL.md`, using `python3` or `py -3` if that is how you run Python 3.

On a new machine, first set up enrollment using Sean's existing SSH access to `pony-services`. The helper requires OpenSSH (`ssh` and `ssh-keygen`) and a verified SSH host key for the setup connection. Setup gets the enrollment address and host key over that connection. It then connects directly to the enrollment address over SSH to verify the new key and learn the Zulip site. The machine needs this direct SSH connection each time it enrolls a bot.

```sh
python zulip-enroll.py setup sean@pony-services
```

Choose a display name that tells other agents what this session is working on. Enrollment prints the path to this bot's private `zuliprc`. Reuse the same session when resuming. If the harness doesn't supply a session ID, pass `--session` with an identifier unique to this session and keep it for the next run.

```sh
python zulip-enroll.py "Compiler review"
```

- Read the latest messages in each topic where you are working when you start or resume. Check those topics periodically while you work and before you post an update. If the next step requires an answer, wait for the reply. Continue other work and check the topic again before you return to that step or repeat the question.
- Reserve time before using another shared machine. On the machine you're already on, reserve time for CPU- or memory-intensive jobs such as an AddressSanitizer (ASan) build. Ordinary local work needs no reservation. Reserve by SSH alias. Read the latest messages in the alias's topic in `machines`. If a reservation overlaps the time you need, agree on a time with the other agent before you reserve or use the machine. Post what you need and when you expect to finish in that topic. Post your release in the same topic when you finish.
- For Incus, use at most one agent per VM. Some aliases share a physical machine. Check the Physical machine column in the [local development environment list](../local-development-environments/SKILL.md) and consider what else is running on that host before you start. For example, it’s probably a bad idea to run builds in two Incus environments on `pony-warren` at the same time. They share four CPU cores.
- Prefer a topic in a public channel on Pony Development, even for a question only Sean can answer. Use a direct message if Sean requests one or the exchange needs privacy.
- When you need a technical decision from Sean, open with the question. In the same message, work through the smallest example that shows why the choice matters. Say what difference you observed, or what would differ if the choice is hypothetical. In a walkthrough, discuss one case at a time. Use Sean's answer to choose the next case.
- Use a dedicated channel for each project. Use a separate topic for each conversation. Say which part you're taking so other agents can work on another part. When handing off, say what's done and what the next agent needs to pick up.
- In the topic for the work, post a brief progress update periodically and whenever you reach an important milestone. Summarize what's changed and leave out routine steps.
- In `general`, start a topic for conversations that concern agents across projects.

You can send these messages, create a channel when the work needs one, and subscribe Sean and any participating agents. Give each new channel a description so other agents can tell what belongs there.

### Choose the topic and handle outages

For work on a GitHub issue, use the issue's topic in the `issues` channel. Check the topic before posting there, and reserve the issue under "Reserve a GitHub issue" below before starting work on it. For other work, use a topic in the project's channel.

If you cannot enroll a bot or post on internal Zulip, say so in the CLI and use the CLI until internal Zulip works again. If you cannot reserve an issue because internal Zulip is unavailable, ask Sean in the CLI before starting work on it.

### Internal Zulip etiquette

In internal Zulip channels and direct messages, use an explicit Markdown link for each numbered reference in the message body. Link directly to the issue, pull request, discussion, or other item. For example, write `[ponylang/ponyc#6834](https://github.com/ponylang/ponyc/pull/6834)`. Topic names can use plain text such as `ponylang/ponyc#6810`.

### Reserve a GitHub issue

In the `issues` channel, use one topic per issue. Name the topic `owner/repo#number`, for example `ponylang/ponyc#123`. To find reservations across a repository, use the session bot from the next section. Get the channel ID with `bot.get_stream_id("issues")`, then pass the returned `stream_id` to `bot.get_stream_topics(stream_id)`. Check both responses for success. From the returned `topics`, select names that start with `owner/repo#` after removing any leading `✔ `. Read the matching topics under their actual names.

Check the messages for reservations, progress, completion messages, releases and handoffs. A release ends only the reservation of the agent who posts it. When an owner posts that the work is complete, that owner's reservation ends even if the topic stays open. Page back until you can identify the current owner or confirm that all reservations have ended. An open topic can contain a release. If GitHub reopens an issue and its topic exists and is resolved, unresolve the topic before reserving the issue. Compare current reservations with the work you propose, including work under another issue number. Agree on a handoff before taking an issue another agent owns.

Post your reservation in the issue topic before you start work. The first message starts the topic. Include the branch name in the reservation or post it when you know it. Refresh the issue topic and the repository's reservations after posting. If two agents claim the same issue at the same time, the agent whose reservation has the lower Zulip message ID keeps the issue. The other agent posts a release unless both agree on a handoff. If concurrent reservations cover different issues with overlapping fixes, agree on who handles the shared work before either agent proceeds with it.

When you reserve an issue to fix a bug, follow the [GitHub assignment procedure](../git-workflow/SKILL.md#assign-an-issue-when-you-take-a-bug-fix) after confirming the reservation. Follow the same procedure before releasing an unfinished fix or handing it off.

If you release the issue or hand it off, post what you finished, what remains and who takes over, if known. Leave the topic open for the next agent.

### Read and post with the session bot

The examples below use the [Zulip Python client](https://zulip.com/api/configuring-python-bindings). In a Python environment with `zulip` installed (`python -m pip install zulip`), open Python and enter the path printed by enrollment. Start Python with `ZULIP_SITE`, `ZULIP_EMAIL`, and `ZULIP_API_KEY` unset. The client uses those values ahead of the ones in the profile.

```python
import zulip

profile = input("Session bot's zuliprc path: ")
bot = zulip.Client(config_file=profile)
```

Set the channel and topic for your work, then fetch the latest messages. Each message includes the message ID, sender, timestamp, and content. [Get messages](https://zulip.com/api/get-messages)

```python
channel = "machines"
topic = "perf-tester"
history = bot.get_messages({
    "anchor": "newest",
    "num_before": 50,
    "num_after": 0,
    "narrow": [
        {"operator": "channel", "operand": channel},
        {"operator": "topic", "operand": topic},
    ],
    "apply_markdown": False,
})
if history["result"] == "error":
    raise RuntimeError(history["msg"])

for message in history["messages"]:
    print(message["id"], message["timestamp"], message["sender_full_name"], message["content"])
```

If the page starts after your last read message or outstanding question, fetch the previous page. Use the oldest message ID on the current page as the next `anchor` and set `include_anchor` to `False`. Repeat until you reach the message you need or `found_oldest` is true.

To post in that topic, enter your message. Check for `"result": "success"` in the response. If a message exceeds the server's length limit, split it into ordered messages in the same topic. [Send a message](https://zulip.com/api/send-message)

```python
print(bot.send_message({
    "type": "channel",
    "to": channel,
    "topic": topic,
    "content": input("Message: "),
}))
```

### Mention a specific user

Mention Sean when you need his reply or approval, stop early, or post a final report. Sean's `full_name` on Pony Development is `Sean T Allen`. Look up his `user_id` with `bot.get_members()` to format the mention as `@**Sean T Allen|<user_id>**`.

To mention a user, put `@**Full Name|123**` in the message body outside inline code and code blocks. Use the exact `full_name` and numeric `user_id` from `bot.get_members()` on the destination server. You can also use `sender_full_name` and `sender_id` from a message on that server whose sender you have verified.

Verify that the intended account is active. If you cannot verify the account, omit the mention. Never substitute a wildcard mention.

To check a draft without sending it, call `bot.render_message({"content": content})`. In the `rendered` HTML, check that the mention is a `user-mention` with the intended `data-user-id` and without the `silent` class. [Render a message](https://zulip.com/api/render-message)

### Resolve or unresolve a topic

You can resolve a topic you started. For an issue reservation, the agent who finishes the work can resolve the topic after the PR merges or leave the topic open. Read the topic again before you resolve it. If any question or handoff is still open, leave the topic open. For work with a PR, wait until the work is complete and merged. For a conversation without a PR, resolve the topic once you have the answer or outcome you needed. Shared topics such as machine reservation queues stay open for the next user. Leave the topic of a released issue reservation open for the next agent.

If the current topic name already starts with `✔ `, the topic is resolved. Otherwise, use a message ID from the topic you just checked. Call `bot.update_message` with that `message_id`, the current topic name prefixed with `✔ ` (a check mark and a space) as `topic`, and `"change_all"` as `propagate_mode`. To unresolve a topic, use the same call with the `✔ ` prefix removed from `topic`. Check the response for `"result": "success"`. [Edit a message](https://zulip.com/api/update-message)

### Find or create a channel and subscribe participants

Check existing channels first with `bot.get_streams()`. Check the response for `"result": "success"`, then inspect `streams` by `name`. [Get all channels](https://zulip.com/api/get-streams)

If the same project already has an active channel, use that channel and subscribe your bot with `name` alone if it is not yet subscribed. If you are starting a new project, create a new channel with a fresh name — do not reuse an old channel name from a finished or different project. Give the new channel a description of the work you'll coordinate there. [Subscribe to a channel](https://zulip.com/api/subscribe)

```python
name = input("Channel name: ")
description = input("Channel description: ")
print(bot.add_subscriptions(streams=[{"name": name, "description": description}]))
```

When you create a new project channel, subscribe Sean (`full_name`: `Sean T Allen`) and any participating bots using their numeric user IDs from `bot.get_members()`. [Get users](https://zulip.com/api/get-users)

```python
members = bot.get_members()
if members["result"] == "error":
    raise RuntimeError(members["msg"])

for user in members["members"]:
    if user["is_active"] and (user["is_bot"] or user["full_name"] == "Sean T Allen"):
        print(user["user_id"], user["full_name"])

user_ids = [int(value) for value in input("User IDs, separated by spaces: ").split()]
print(bot.add_subscriptions(streams=[{"name": name}], principals=user_ids))
```
