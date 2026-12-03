---
name: graphql-bash
description: Load when reading, listing, or setting GitHub Issue Fields (such as Review Level or Priority) via issue-field.py, or when writing gh api graphql mutations or queries via the Bash tool.
disable-model-invocation: false
---

# GitHub Issue Fields (`Review Level`, `Priority`)

GitHub single-select **Issue Fields** live directly on issues (`issueFieldValues` / `repository.issueFields`), **not** on GitHub Projects v2 (`projectsV2`). Do not query `projectsV2` or `gh issue view` for them, and do not hand-write GraphQL when `issue-field.py` handles the operation.

Run `issue-field.py` from this skill's directory (`~/.claude/skills/graphql-bash/issue-field.py` in Claude Code, or `~/.agents/skills/graphql-bash/issue-field.py` in Codex/Antigravity):

```sh
# Read one field on an issue (prints the option name, or nothing if unset)
python3 ~/.claude/skills/graphql-bash/issue-field.py get OWNER/REPO NUMBER "Review Level"

# Read all single-select issue fields on an issue (JSON)
python3 ~/.claude/skills/graphql-bash/issue-field.py get OWNER/REPO NUMBER

# List valid fields and options defined on a repo
python3 ~/.claude/skills/graphql-bash/issue-field.py options OWNER/REPO

# Set or update a field on an issue (verifies the mutation echoed the new value)
python3 ~/.claude/skills/graphql-bash/issue-field.py set OWNER/REPO NUMBER "Review Level" High --rationale "Reason (<= 280 chars)"

# List open issues in one repo (with optional --field/--unset/--since/--updated-since/--jsonl)
python3 ~/.claude/skills/graphql-bash/issue-field.py list OWNER/REPO --field "Review Level" --unset --since YYYY-MM-DD

# List open issues across all non-archived repos in an org
python3 ~/.claude/skills/graphql-bash/issue-field.py list-org ORG --field "Review Level" --unset --since YYYY-MM-DD
```

If you need raw GraphQL queries for Issue Fields, see `references/set-issue-field.md`.

# GraphQL via Bash — Escaping Workaround

Claude Code's bash tool escapes exclamation marks, which corrupts GraphQL type syntax (`ID!` and `String!`). To work around this, write the query to a temporary file and read it with command substitution. For the body, use `-F body=@file` to read from a file. Example:
```
# Write query to file (use the Write tool — don't echo/cat, same escaping problem)
# _tmp_query.graphql contains: mutation($id: ID!, $body: String!) { ... }

gh api graphql \
  -f query="$(cat _tmp_query.graphql)" \
  -f id='NODE_ID' \
  -F body=@body_content.md \
  --jq '.data.updateDiscussion.discussion.url'
```
Clean up temp files after use.

# Recipes

For other task-specific GraphQL procedures, read the matching file in `references/`:

- Set a GitHub issue's type after creating it: `references/set-issue-type.md`.
- Raw GraphQL queries for GitHub Issue Fields (`Review Level`, `Priority`): `references/set-issue-field.md`.
