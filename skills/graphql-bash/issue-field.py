#!/usr/bin/env python3
"""Read, list, and set GitHub single-select Issue Fields via `gh api graphql`.

GitHub Issue Fields (such as `Review Level` and `Priority`) live directly on
issues (`issueFieldValues` / `repository.issueFields`), not on Projects v2.
This script wraps `gh api graphql` directly so callers never have to write
GraphQL union syntax or deal with shell `!` escaping.
"""

import argparse
import json
import subprocess
import sys


READ_ISSUE_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    issue(number: $number) {
      id
      issueFieldValues(first: 20) {
        nodes {
          ... on IssueFieldSingleSelectValue {
            field {
              ... on IssueFieldSingleSelect {
                name
              }
            }
            name
          }
        }
      }
    }
  }
}
"""

REPO_FIELDS_QUERY = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    issueFields(first: 20) {
      nodes {
        ... on IssueFieldSingleSelect {
          id
          name
          options {
            id
            name
          }
        }
      }
    }
  }
}
"""

RESOLVE_SET_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    issueFields(first: 20) {
      nodes {
        ... on IssueFieldSingleSelect {
          id
          name
          options {
            id
            name
          }
        }
      }
    }
    issue(number: $number) {
      id
    }
  }
}
"""

SET_FIELD_MUTATION = """
mutation($issueId: ID!, $fieldId: ID!, $optionId: ID!, $rationale: String) {
  setIssueFieldValue(input: {
    issueId: $issueId,
    issueFields: [{
      fieldId: $fieldId,
      singleSelectOptionId: $optionId,
      rationale: $rationale
    }]
  }) {
    issueFieldValues {
      ... on IssueFieldSingleSelectValue {
        field {
          ... on IssueFieldSingleSelect {
            name
          }
        }
        name
      }
    }
  }
}
"""

LIST_REPO_QUERY = """
query($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    issues(states: OPEN, first: 100, after: $cursor) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        id
        number
        title
        createdAt
        updatedAt
        labels(first: 20) {
          nodes {
            name
          }
        }
        issueFieldValues(first: 20) {
          nodes {
            ... on IssueFieldSingleSelectValue {
              field {
                ... on IssueFieldSingleSelect {
                  name
                }
              }
              name
            }
          }
        }
      }
    }
  }
}
"""

LIST_ORG_QUERY = """
query($searchQuery: String!, $cursor: String) {
  search(query: $searchQuery, type: ISSUE, first: 100, after: $cursor) {
    issueCount
    pageInfo {
      hasNextPage
      endCursor
    }
    nodes {
      ... on Issue {
        id
        number
        title
        createdAt
        updatedAt
        repository {
          nameWithOwner
        }
        labels(first: 20) {
          nodes {
            name
          }
        }
        issueFieldValues(first: 20) {
          nodes {
            ... on IssueFieldSingleSelectValue {
              field {
                ... on IssueFieldSingleSelect {
                  name
                }
              }
              name
            }
          }
        }
      }
    }
  }
}
"""


class IssueFieldError(RuntimeError):
    """Raised when a GitHub query, mutation, or argument check fails."""


def split_repo(repo):
    parts = repo.split("/")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise IssueFieldError(f"Expected OWNER/REPO, got: {repo!r}")
    return parts[0], parts[1]


def graphql(query, variables=None, runner=subprocess.run):
    cmd = ["gh", "api", "graphql", "-f", f"query={query}"]
    for key, value in (variables or {}).items():
        if value is None:
            continue
        if isinstance(value, bool):
            cmd.extend(["-F", f"{key}={'true' if value else 'false'}"])
        elif isinstance(value, int):
            cmd.extend(["-F", f"{key}={value}"])
        else:
            cmd.extend(["-f", f"{key}={value}"])

    result = runner(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or f"exit {result.returncode}"
        raise IssueFieldError(f"gh api graphql failed: {detail}")

    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise IssueFieldError(f"Invalid JSON from gh api graphql: {exc}") from exc

    if payload.get("errors"):
        messages = "; ".join(e.get("message", str(e)) for e in payload["errors"])
        raise IssueFieldError(f"GraphQL error: {messages}")

    return payload.get("data") or {}


def extract_fields(field_values_obj):
    nodes = (field_values_obj or {}).get("nodes") or []
    fields = {}
    for node in nodes:
        if not isinstance(node, dict):
            continue
        field = node.get("field")
        if isinstance(field, dict) and field.get("name") and node.get("name") is not None:
            fields[field["name"]] = node["name"]
    return fields


def extract_repo_field_defs(issue_fields_obj):
    nodes = (issue_fields_obj or {}).get("nodes") or []
    defs = {}
    for node in nodes:
        if not isinstance(node, dict) or not node.get("name") or not node.get("id"):
            continue
        options = {
            opt["name"]: opt["id"]
            for opt in (node.get("options") or [])
            if isinstance(opt, dict) and opt.get("name") and opt.get("id")
        }
        defs[node["name"]] = {"id": node["id"], "options": options}
    return defs


def normalize_issue(node, include_repo=False):
    item = {
        "id": node["id"],
        "number": node["number"],
        "title": node["title"],
        "createdAt": node["createdAt"],
        "updatedAt": node["updatedAt"],
        "labels": [
            lbl["name"]
            for lbl in ((node.get("labels") or {}).get("nodes") or [])
            if isinstance(lbl, dict) and lbl.get("name")
        ],
        "fields": extract_fields(node.get("issueFieldValues")),
    }
    if include_repo:
        repo = (node.get("repository") or {}).get("nameWithOwner")
        item = {"repo": repo, **item}
    return item


def filter_issues(issues, field=None, unset=False, since=None, updated_since=None):
    out = []
    for issue in issues:
        if since and issue["createdAt"] < since:
            continue
        if updated_since and issue["updatedAt"] < updated_since:
            continue
        if unset and field and field in issue["fields"]:
            continue
        out.append(issue)
    return out


def cmd_get(args, runner=subprocess.run):
    owner, name = split_repo(args.repo)
    data = graphql(
        READ_ISSUE_QUERY,
        {"owner": owner, "name": name, "number": args.number},
        runner=runner,
    )
    repo = data.get("repository")
    if not repo:
        raise IssueFieldError(f"Repository not found: {args.repo}")
    issue = repo.get("issue")
    if not issue:
        raise IssueFieldError(f"Issue not found: {args.repo}#{args.number}")

    fields = extract_fields(issue.get("issueFieldValues"))
    if args.field:
        value = fields.get(args.field)
        if value is not None:
            print(value)
    else:
        print(json.dumps(fields, indent=2, sort_keys=True))


def cmd_options(args, runner=subprocess.run):
    owner, name = split_repo(args.repo)
    data = graphql(REPO_FIELDS_QUERY, {"owner": owner, "name": name}, runner=runner)
    repo = data.get("repository")
    if not repo:
        raise IssueFieldError(f"Repository not found: {args.repo}")

    defs = extract_repo_field_defs(repo.get("issueFields"))
    if args.field:
        if args.field not in defs:
            available = ", ".join(sorted(defs)) or "(none)"
            raise IssueFieldError(
                f"Field {args.field!r} not defined on {args.repo}. Available: {available}"
            )
        for opt_name in defs[args.field]["options"]:
            print(opt_name)
    else:
        summary = {fname: list(fdef["options"].keys()) for fname, fdef in sorted(defs.items())}
        print(json.dumps(summary, indent=2))


def cmd_set(args, runner=subprocess.run):
    if args.rationale is not None and len(args.rationale) > 280:
        raise IssueFieldError(
            f"Rationale must be at most 280 characters (got {len(args.rationale)})."
        )
    owner, name = split_repo(args.repo)
    data = graphql(
        RESOLVE_SET_QUERY,
        {"owner": owner, "name": name, "number": args.number},
        runner=runner,
    )
    repo = data.get("repository")
    if not repo:
        raise IssueFieldError(f"Repository not found: {args.repo}")
    issue = repo.get("issue")
    if not issue:
        raise IssueFieldError(f"Issue not found: {args.repo}#{args.number}")

    defs = extract_repo_field_defs(repo.get("issueFields"))
    if args.field not in defs:
        available = ", ".join(sorted(defs)) or "(none)"
        raise IssueFieldError(
            f"Field {args.field!r} not defined on {args.repo}. Available: {available}"
        )
    options = defs[args.field]["options"]
    if args.value not in options:
        valid = ", ".join(options.keys()) or "(none)"
        raise IssueFieldError(
            f"Option {args.value!r} not valid for {args.field!r} on {args.repo}. Valid: {valid}"
        )

    variables = {
        "issueId": issue["id"],
        "fieldId": defs[args.field]["id"],
        "optionId": options[args.value],
    }
    if args.rationale is not None:
        variables["rationale"] = args.rationale

    mut_data = graphql(SET_FIELD_MUTATION, variables, runner=runner)
    values = (mut_data.get("setIssueFieldValue") or {}).get("issueFieldValues") or []
    echoed = extract_fields({"nodes": values}).get(args.field)
    if echoed != args.value:
        raise IssueFieldError(
            f"Mutation did not confirm {args.field}={args.value!r} (got {echoed!r})."
        )
    print(echoed)


def print_issues(issues, jsonl=False):
    if jsonl:
        for item in issues:
            print(json.dumps(item, sort_keys=True))
    else:
        print(json.dumps(issues, indent=2, sort_keys=True))


def cmd_list(args, runner=subprocess.run):
    if args.unset and not args.field:
        raise IssueFieldError("--unset requires --field.")
    owner, name = split_repo(args.repo)
    issues = []
    cursor = None
    while True:
        data = graphql(
            LIST_REPO_QUERY,
            {"owner": owner, "name": name, "cursor": cursor},
            runner=runner,
        )
        repo = data.get("repository")
        if not repo:
            raise IssueFieldError(f"Repository not found: {args.repo}")
        conn = repo.get("issues") or {}
        for node in conn.get("nodes") or []:
            if isinstance(node, dict) and node.get("id"):
                issues.append(normalize_issue(node, include_repo=False))
        page_info = conn.get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            break
        cursor = page_info.get("endCursor")
        if not cursor:
            break

    filtered = filter_issues(
        issues,
        field=args.field,
        unset=args.unset,
        since=args.since,
        updated_since=args.updated_since,
    )
    print_issues(filtered, jsonl=args.jsonl)


def cmd_list_org(args, runner=subprocess.run):
    if args.unset and not args.field:
        raise IssueFieldError("--unset requires --field.")
    terms = [f"org:{args.org}", "is:issue", "is:open", "archived:false"]
    if args.since:
        terms.append(f"created:>={args.since}")
    if args.updated_since:
        terms.append(f"updated:>={args.updated_since}")
    search_query = " ".join(terms)

    issues = []
    cursor = None
    warned = False
    while True:
        data = graphql(
            LIST_ORG_QUERY,
            {"searchQuery": search_query, "cursor": cursor},
            runner=runner,
        )
        search = data.get("search") or {}
        count = search.get("issueCount") or 0
        if count > 900 and not warned:
            print(
                f"WARNING: GitHub Search matched {count} issues (cap is 1000). "
                "Split the date range or run per-repository with `list`.",
                file=sys.stderr,
            )
            warned = True
        for node in search.get("nodes") or []:
            if isinstance(node, dict) and node.get("id"):
                issues.append(normalize_issue(node, include_repo=True))
        page_info = search.get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            break
        cursor = page_info.get("endCursor")
        if not cursor:
            break

    filtered = filter_issues(
        issues,
        field=args.field,
        unset=args.unset,
        since=args.since,
        updated_since=args.updated_since,
    )
    print_issues(filtered, jsonl=args.jsonl)


def build_parser():
    parser = argparse.ArgumentParser(
        description="Read, list, and set GitHub single-select Issue Fields via gh api graphql."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_get = sub.add_parser("get", help="Read one or all single-select issue fields on an issue.")
    p_get.add_argument("repo", help="Repository as OWNER/REPO")
    p_get.add_argument("number", type=int, help="Issue number")
    p_get.add_argument("field", nargs="?", help="Field name (e.g. 'Review Level'). Omit for JSON of all fields.")
    p_get.set_defaults(func=cmd_get)

    p_opt = sub.add_parser("options", help="List single-select issue fields and options defined on a repo.")
    p_opt.add_argument("repo", help="Repository as OWNER/REPO")
    p_opt.add_argument("field", nargs="?", help="Optional field name to list options for.")
    p_opt.set_defaults(func=cmd_options)

    p_set = sub.add_parser("set", help="Set a single-select issue field value on an issue.")
    p_set.add_argument("repo", help="Repository as OWNER/REPO")
    p_set.add_argument("number", type=int, help="Issue number")
    p_set.add_argument("field", help="Field name (e.g. 'Review Level' or 'Priority')")
    p_set.add_argument("value", help="Option name (e.g. High, Medium, Low, None)")
    p_set.add_argument("--rationale", help="Optional rationale (at most 280 characters)")
    p_set.set_defaults(func=cmd_set)

    for cmd_name, target_arg, target_help, handler in (
        ("list", "repo", "Repository as OWNER/REPO", cmd_list),
        ("list-org", "org", "GitHub organization name (e.g. ponylang)", cmd_list_org),
    ):
        p_ls = sub.add_parser(cmd_name, help=f"List open issues and their issue fields ({cmd_name}).")
        p_ls.add_argument(target_arg, help=target_help)
        p_ls.add_argument("--field", help="Field name for --unset filtering")
        p_ls.add_argument("--unset", action="store_true", help="Only return issues where --field is unset")
        p_ls.add_argument("--since", help="Only return issues created on or after ISO date (YYYY-MM-DD or ISO-8601)")
        p_ls.add_argument("--updated-since", help="Only return issues updated on or after ISO date (YYYY-MM-DD or ISO-8601)")
        p_ls.add_argument("--jsonl", action="store_true", help="Emit one JSON object per line instead of a JSON array")
        p_ls.set_defaults(func=handler)

    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        args.func(args)
    except IssueFieldError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
