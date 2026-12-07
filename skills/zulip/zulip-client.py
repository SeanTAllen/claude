#!/usr/bin/env python3
"""Zero-dependency Zulip REST API client using Python's standard library.

Reads `[api]` (`site`, `email`, `key`) from a zuliprc file (`--config PATH`,
defaulting to `~/.zuliprc`) and ignores `ZULIP_*` environment variables so a
stale environment never overrides the selected bot or server.
"""

import argparse
import base64
import configparser
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


RESOLVED_PREFIX = "\u2714 "


class ZulipError(RuntimeError):
    """Raised when configuration loading or a Zulip API call fails."""


def load_config(config_path):
    path = Path(config_path).expanduser()
    if not path.is_file():
        raise ZulipError(f"zuliprc file not found: {path}")

    parser = configparser.ConfigParser(interpolation=None)
    try:
        with path.open(encoding="utf-8") as fh:
            parser.read_file(fh)
        site = parser["api"]["site"].strip().rstrip("/")
        email = parser["api"]["email"].strip()
        key = parser["api"]["key"].strip()
    except (configparser.Error, KeyError, UnicodeError) as exc:
        raise ZulipError(f"Invalid zuliprc {path}: {exc}") from None

    if not site or not email or not key:
        raise ZulipError(f"Incomplete [api] section in {path} (need site, email, key).")
    return site, email, key


def read_content(args):
    if args.content is not None:
        return args.content
    if args.content_file is not None:
        try:
            return Path(args.content_file).read_text(encoding="utf-8")
        except OSError as exc:
            raise ZulipError(f"Cannot read content file {args.content_file}: {exc}") from None
    if args.stdin:
        return sys.stdin.read()
    raise ZulipError("Provide one of --content, --content-file, or --stdin.")


def api_request(
    config_path,
    method,
    endpoint,
    params=None,
    opener=urllib.request.urlopen,
    timeout=30,
):
    site, email, key = load_config(config_path)
    url = f"{site}/api/v1/{endpoint.lstrip('/')}"
    encoded = urllib.parse.urlencode(params or {})
    data = None
    headers = {
        "Authorization": "Basic "
        + base64.b64encode(f"{email}:{key}".encode("utf-8")).decode("ascii"),
        "Accept": "application/json",
    }

    if method.upper() == "GET":
        if encoded:
            url = f"{url}?{encoded}"
    else:
        data = encoded.encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"

    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with opener(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read().decode("utf-8", errors="replace")
        finally:
            exc.close()
        try:
            err_json = json.loads(body)
            detail = err_json.get("msg") or body
        except json.JSONDecodeError:
            detail = body or str(exc)
        raise ZulipError(f"HTTP {exc.code} {method} {endpoint}: {detail}") from None
    except urllib.error.URLError as exc:
        raise ZulipError(f"Network error for {method} {endpoint}: {exc.reason}") from None

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ZulipError(f"Invalid JSON from {method} {endpoint}: {exc}") from None

    if payload.get("result") != "success":
        raise ZulipError(f"Zulip API error: {payload.get('msg', payload)}")
    return payload


def cmd_read(args, opener=urllib.request.urlopen):
    narrow = []
    if args.channel:
        narrow.append({"operator": "channel", "operand": args.channel})
    if args.topic is not None:
        narrow.append({"operator": "topic", "operand": args.topic})
    if not narrow:
        raise ZulipError("Specify at least --channel.")

    params = {
        "anchor": str(args.anchor),
        "num_before": str(args.limit),
        "num_after": "0",
        "include_anchor": "false" if args.exclude_anchor else "true",
        "apply_markdown": "true" if args.html else "false",
        "narrow": json.dumps(narrow),
    }
    data = api_request(args.config, "GET", "messages", params=params, opener=opener)
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
        return

    messages = data.get("messages") or []
    for msg in messages:
        topic = msg.get("subject", "")
        print(
            f"[{msg['id']}] {msg['timestamp']} {msg['sender_full_name']} "
            f"(id={msg['sender_id']}) #{args.channel} > {topic}"
        )
        print(msg.get("content", ""))
        print()

    if not messages:
        print("(no messages)")
    elif not data.get("found_oldest"):
        oldest = messages[0]["id"]
        print(
            f"(more older messages available; pass --anchor {oldest} --exclude-anchor)",
            file=sys.stderr,
        )


def channel_id(args, opener):
    info = api_request(args.config, "GET", "get_stream_id", params={"stream": args.channel}, opener=opener)
    return info["stream_id"]


def subscribe_existing(args, opener):
    stream_id = channel_id(args, opener)
    api_request(args.config, "POST", "users/me/subscriptions",
                params={"subscriptions": json.dumps([{"name": args.channel}]), "authorization_errors_fatal": "true"},
                opener=opener)
    return stream_id


def cmd_follow(args, opener=urllib.request.urlopen):
    if args.command == "follow":
        stream_id = subscribe_existing(args, opener)
        if channel_id(args, opener) != stream_id:
            raise ZulipError("The channel changed during subscription. Check its name and try again.")
        policy = 3
    else:
        stream_id = channel_id(args, opener)
        policy = 0
    data = api_request(args.config, "POST", "user_topics",
                       params={"stream_id": stream_id, "topic": args.topic, "visibility_policy": policy}, opener=opener)
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
    else:
        status = "Following" if policy == 3 else "Restored channel default for"
        print(f"{status} #{args.channel} > {args.topic}")


def cmd_send(args, opener=urllib.request.urlopen):
    content = read_content(args)
    subscribe_existing(args, opener)
    params = {
        "type": "channel",
        "to": args.channel,
        "topic": args.topic,
        "content": content,
    }
    data = api_request(args.config, "POST", "messages", params=params, opener=opener)
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
    else:
        print(data["id"])


def cmd_dm(args, opener=urllib.request.urlopen):
    content = read_content(args)
    params = {
        "type": "direct",
        "to": json.dumps(args.to),
        "content": content,
    }
    data = api_request(args.config, "POST", "messages", params=params, opener=opener)
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
    else:
        print(data["id"])


def cmd_render(args, opener=urllib.request.urlopen):
    content = read_content(args)
    data = api_request(
        args.config,
        "POST",
        "messages/render",
        params={"content": content},
        opener=opener,
    )
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
    else:
        print(data.get("rendered", ""))


def cmd_resolve(args, opener=urllib.request.urlopen):
    if args.topic.startswith(RESOLVED_PREFIX):
        print(args.topic)
        return
    new_topic = RESOLVED_PREFIX + args.topic
    data = api_request(
        args.config,
        "PATCH",
        f"messages/{args.message_id}",
        params={"topic": new_topic, "propagate_mode": "change_all"},
        opener=opener,
    )
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
    else:
        print(new_topic)


def cmd_unresolve(args, opener=urllib.request.urlopen):
    if not args.topic.startswith(RESOLVED_PREFIX):
        print(args.topic)
        return
    new_topic = args.topic[len(RESOLVED_PREFIX):]
    data = api_request(
        args.config,
        "PATCH",
        f"messages/{args.message_id}",
        params={"topic": new_topic, "propagate_mode": "change_all"},
        opener=opener,
    )
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
    else:
        print(new_topic)


def channel_folders(args, opener):
    data = api_request(args.config, "GET", "channel_folders", params={"include_archived": "true"}, opener=opener)
    return data.get("channel_folders") or []


def folder_id_for_new_channel(args, opener):
    folders = [folder for folder in channel_folders(args, opener) if not folder.get("is_archived")]
    matches = [folder["id"] for folder in folders if folder["name"] == args.folder]
    if not matches:
        names = ", ".join(sorted(folder["name"] for folder in folders)) or "none"
        raise ZulipError(f"No channel folder named {args.folder!r}. Folders: {names}.")
    # A get_stream_id lookup of a missing channel fails with a generic BAD_REQUEST, which cannot be
    # told apart from other errors, so look for the name in the channel list.
    data = api_request(
        args.config,
        "GET",
        "streams",
        params={"include_public": "true", "include_subscribed": "true"},
        opener=opener,
    )
    wanted = args.channel.casefold()
    if any(stream.get("name", "").casefold() == wanted for stream in data.get("streams") or []):
        raise ZulipError(
            f"Channel {args.channel!r} already exists. --folder applies only to a new channel; "
            "run subscribe without --folder to join it."
        )
    return matches[0]


def cmd_channels(args, opener=urllib.request.urlopen):
    params = {
        "include_public": "true",
        "include_subscribed": "true",
    }
    if args.include_all:
        params["include_all_active"] = "true"
    data = api_request(args.config, "GET", "streams", params=params, opener=opener)
    if args.json:
        print(json.dumps(data.get("streams") or [], indent=2, sort_keys=True))
        return
    folders = {folder["id"]: folder["name"] for folder in channel_folders(args, opener)}
    for stream in sorted(data.get("streams") or [], key=lambda s: s.get("name", "").lower()):
        desc = (stream.get("description") or "").strip()
        suffix = f" — {desc}" if desc else ""
        folder_id = stream.get("folder_id")
        folder = "-" if folder_id is None else folders.get(folder_id, str(folder_id))
        print(f"{stream['stream_id']}\t{folder}\t{stream['name']}{suffix}")


def cmd_topics(args, opener=urllib.request.urlopen):
    stream_id = args.channel_id
    if stream_id is None:
        if not args.channel:
            raise ZulipError("Provide --channel NAME or --channel-id ID.")
        stream_id = channel_id(args, opener)

    data = api_request(
        args.config,
        "GET",
        f"users/me/{stream_id}/topics",
        opener=opener,
    )
    topics = data.get("topics") or []
    if args.json:
        print(json.dumps(topics, indent=2, sort_keys=True))
        return
    for topic in topics:
        print(f"{topic['max_id']}\t{topic['name']}")


def cmd_subscribe(args, opener=urllib.request.urlopen):
    spec = {"name": args.channel}
    if args.description is not None:
        spec["description"] = args.description
    params = {"subscriptions": json.dumps([spec])}
    if args.folder is not None:
        params["folder_id"] = folder_id_for_new_channel(args, opener)
    if args.principals:
        params["principals"] = json.dumps(args.principals)
    data = api_request(
        args.config,
        "POST",
        "users/me/subscriptions",
        params=params,
        opener=opener,
    )
    print(
        json.dumps(
            {
                "subscribed": data.get("subscribed") or {},
                "already_subscribed": data.get("already_subscribed") or {},
            },
            indent=2,
            sort_keys=True,
        )
    )


def cmd_whoami(args, opener=urllib.request.urlopen):
    data = api_request(args.config, "GET", "users/me", opener=opener)
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
        return
    print(f"{data['user_id']}\t{data['full_name']}\t{data['email']}")


def cmd_members(args, opener=urllib.request.urlopen):
    data = api_request(args.config, "GET", "users", opener=opener)
    members = data.get("members") or []
    filtered = []
    needle = (args.search or "").lower()
    for user in members:
        if args.active_only and not user.get("is_active"):
            continue
        if needle:
            haystack = f"{user.get('full_name', '')} {user.get('email', '')}".lower()
            if needle not in haystack:
                continue
        filtered.append(user)

    if args.json:
        print(json.dumps(filtered, indent=2, sort_keys=True))
        return
    for user in sorted(filtered, key=lambda u: u.get("user_id", 0)):
        kind = "bot" if user.get("is_bot") else "human"
        state = "active" if user.get("is_active") else "inactive"
        print(f"{user['user_id']}\t{user['full_name']}\t{kind}\t{state}")


def add_common_args(subparser):
    subparser.add_argument(
        "--config",
        default="~/.zuliprc",
        help="Path to zuliprc file (defaults to ~/.zuliprc; ignores ZULIP_* env vars).",
    )
    subparser.add_argument("--json", action="store_true", help="Print raw JSON response.")


def add_content_args(subparser):
    group = subparser.add_mutually_exclusive_group(required=True)
    group.add_argument("--content", help="Message markdown content.")
    group.add_argument("--content-file", help="Read message markdown content from a file.")
    group.add_argument("--stdin", action="store_true", help="Read message markdown content from stdin.")


def build_parser():
    parser = argparse.ArgumentParser(
        description="Zero-dependency Zulip REST client (stdlib only)."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_read = sub.add_parser("read", help="Read messages from a channel or topic.")
    add_common_args(p_read)
    p_read.add_argument("--channel", required=True, help="Channel (stream) name.")
    p_read.add_argument("--topic", help="Topic name (optional).")
    p_read.add_argument("--limit", type=int, default=50, help="Number of messages before anchor (default 50).")
    p_read.add_argument("--anchor", default="newest", help="Anchor message ID or 'newest' (default newest).")
    p_read.add_argument("--exclude-anchor", action="store_true", help="Set include_anchor=false for backward pagination.")
    p_read.add_argument("--html", action="store_true", help="Request rendered HTML instead of raw markdown.")
    p_read.set_defaults(func=cmd_read)

    p_send = sub.add_parser("send", help="Subscribe to an existing channel and send a message to a topic.")
    add_common_args(p_send)
    p_send.add_argument("--channel", required=True, help="Channel (stream) name.")
    p_send.add_argument("--topic", required=True, help="Topic name.")
    add_content_args(p_send)
    p_send.set_defaults(func=cmd_send)

    for command, help_text in (
        ("follow", "Subscribe to the channel and follow the topic without posting."),
        ("unfollow", "Restore the topic’s channel default and keep the channel subscription."),
    ):
        topic = sub.add_parser(command, help=help_text)
        add_common_args(topic)
        topic.add_argument("--channel", required=True, help="Channel name.")
        topic.add_argument("--topic", required=True, help="Topic name.")
        topic.set_defaults(func=cmd_follow)

    p_dm = sub.add_parser("dm", help="Send a direct message to one or more user IDs.")
    add_common_args(p_dm)
    p_dm.add_argument("--to", type=int, nargs="+", required=True, help="Recipient numeric user ID(s).")
    add_content_args(p_dm)
    p_dm.set_defaults(func=cmd_dm)

    p_render = sub.add_parser("render", help="Render markdown without sending to check mentions.")
    add_common_args(p_render)
    add_content_args(p_render)
    p_render.set_defaults(func=cmd_render)

    p_res = sub.add_parser("resolve", help="Mark a topic resolved (prefix with '✔ ').")
    add_common_args(p_res)
    p_res.add_argument("--message-id", type=int, required=True, help="Message ID in the topic.")
    p_res.add_argument("--topic", required=True, help="Current topic name.")
    p_res.set_defaults(func=cmd_resolve)

    p_unres = sub.add_parser("unresolve", help="Unresolve a topic (remove leading '✔ ').")
    add_common_args(p_unres)
    p_unres.add_argument("--message-id", type=int, required=True, help="Message ID in the topic.")
    p_unres.add_argument("--topic", required=True, help="Current topic name.")
    p_unres.set_defaults(func=cmd_unresolve)

    p_ch = sub.add_parser("channels", help="List available channels (streams).")
    add_common_args(p_ch)
    p_ch.add_argument("--include-all", action="store_true", help="Include all active channels.")
    p_ch.set_defaults(func=cmd_channels)

    p_top = sub.add_parser("topics", help="List recent topics in a channel.")
    add_common_args(p_top)
    p_top.add_argument("--channel", help="Channel name.")
    p_top.add_argument("--channel-id", type=int, help="Numeric channel ID.")
    p_top.set_defaults(func=cmd_topics)

    p_sub = sub.add_parser("subscribe", help="Create or subscribe to a channel, optionally subscribing other users.")
    add_common_args(p_sub)
    p_sub.add_argument("--channel", required=True, help="Channel name.")
    p_sub.add_argument("--description", help="Description when creating a new channel.")
    p_sub.add_argument(
        "--folder",
        help="Channel folder for a new channel. Fails if the channel already exists.",
    )
    p_sub.add_argument("--principals", type=int, nargs="+", help="Numeric user IDs to subscribe.")
    p_sub.set_defaults(func=cmd_subscribe)

    p_whoami = sub.add_parser("whoami", help="Show the configured account's user ID, display name, and email.")
    add_common_args(p_whoami)
    p_whoami.set_defaults(func=cmd_whoami)

    p_mem = sub.add_parser("members", help="List users and numeric user IDs on the server.")
    add_common_args(p_mem)
    p_mem.add_argument("--active-only", action="store_true", help="Only list active accounts.")
    p_mem.add_argument("--search", help="Case-insensitive substring filter on full name or email.")
    p_mem.set_defaults(func=cmd_members)

    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        args.func(args)
    except ZulipError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
