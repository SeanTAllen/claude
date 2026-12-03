# Recipe — read or set a GitHub issue field

**Prefer `../issue-field.py`** (see `../SKILL.md`) for reading, listing, and setting GitHub single-select Issue Fields — it wraps these GraphQL calls directly with no bash `!` escaping or union syntax to write by hand.

GitHub single-select **Issue Fields** (such as `Review Level` or `Priority`) live directly on the issue (`issueFieldValues` / `repository.issueFields`), **not** on GitHub Projects v2 (`projectsV2` / `projectItems`). Do not query `projectsV2` for them (that requires `read:project` scope and looks in the wrong place). They cannot be read or set through `gh issue view` / `gh issue edit` — use `../issue-field.py` or the raw GraphQL queries below. Step 3 uses `ID!` variables, so it needs the temp-file escaping workaround from this skill's `SKILL.md`.

## Read a single-select field value on an issue

Swap `Review Level` for the field name you want:
```
gh api graphql \
  -f query='{ repository(owner: "OWNER", name: "REPO") { issue(number: NUMBER) { issueFieldValues(first: 20) { nodes { ... on IssueFieldSingleSelectValue { field { ... on IssueFieldSingleSelect { name } } name } } } } } }' \
  --jq '.data.repository.issue.issueFieldValues.nodes[]? | select(.field.name == "Review Level") | .name'
```
If the field is unset or the repository does not define it, this returns nothing.

## List open issues with their single-select field values

Single repository (no 1,000-item cap) — use `--paginate` with `$endCursor: String`:
```
gh api graphql --paginate \
  -f query='query($endCursor: String) { repository(owner: "OWNER", name: "REPO") { issues(states: OPEN, first: 100, after: $endCursor) { pageInfo { hasNextPage endCursor } nodes { id number title createdAt updatedAt issueFieldValues(first: 20) { nodes { ... on IssueFieldSingleSelectValue { field { ... on IssueFieldSingleSelect { name } } name } } } } } } }' \
  --jq '.data.repository.issues.nodes[] | {id, number, title, createdAt, updatedAt, fields: ([.issueFieldValues.nodes[]? | select(.field) | {key: .field.name, value: .name}] | from_entries)}'
```

Organization-wide across all non-archived repositories (for rolling windows such as `created:>=YYYY-MM-DD`):
```
gh api graphql --paginate \
  -f query='query($endCursor: String) { search(query: "org:ORG is:issue is:open archived:false created:>=YYYY-MM-DD", type: ISSUE, first: 100, after: $endCursor) { issueCount pageInfo { hasNextPage endCursor } nodes { ... on Issue { id number title createdAt updatedAt repository { nameWithOwner } issueFieldValues(first: 20) { nodes { ... on IssueFieldSingleSelectValue { field { ... on IssueFieldSingleSelect { name } } name } } } } } } }' \
  --jq '.data.search.nodes[] | {repo: .repository.nameWithOwner, id, number, title, createdAt, updatedAt, fields: ([.issueFieldValues.nodes[]? | select(.field) | {key: .field.name, value: .name}] | from_entries)}'
```
GitHub Search caps results at 1,000 items per query. If `issueCount` exceeds 900 (for example, on a full org catch-up), split the date range or iterate non-archived repositories with the single-repository query above.

## Set or update a single-select field value on an issue

1. Resolve the field node ID and option node ID by name. Query the repository (works for both organization and personal-account repositories that define issue fields). Swap `Review Level` and `High` for the field and option you want:
```
gh api graphql \
  -f query='{ repository(owner: "OWNER", name: "REPO") { issueFields(first: 20) { nodes { ... on IssueFieldSingleSelect { id name options { id name } } } } } }' \
  --jq '.data.repository.issueFields.nodes[]? | select(.name == "Review Level") | {fieldId: .id, optionId: (.options[] | select(.name == "High") | .id)}'
```
If this returns nothing, the repository does not define that field or option — stop here without asking Sean to set it by hand.

2. Get the issue's node ID:
```
gh issue view NUMBER --repo OWNER/REPO --json id --jq '.id'
```

3. Run the mutation. Write the query to a temp file per the escaping workaround, then run `setIssueFieldValue` (optional `rationale` accepts up to 280 characters):
```
# _tmp_set_field.graphql contains:
# mutation($issueId: ID!, $fieldId: ID!, $optionId: ID!, $rationale: String) {
#   setIssueFieldValue(input: {
#     issueId: $issueId,
#     issueFields: [{
#       fieldId: $fieldId,
#       singleSelectOptionId: $optionId,
#       rationale: $rationale
#     }]
#   }) {
#     issueFieldValues {
#       ... on IssueFieldSingleSelectValue {
#         field { ... on IssueFieldSingleSelect { name } }
#         name
#       }
#     }
#   }
# }

gh api graphql \
  -f query="$(cat _tmp_set_field.graphql)" \
  -f issueId='ISSUE_NODE_ID' \
  -f fieldId='FIELD_NODE_ID' \
  -f optionId='OPTION_NODE_ID' \
  -f rationale='Diagnosis showed cross-subsystem impact; raised Review Level to High.' \
  --jq '.data.setIssueFieldValue.issueFieldValues[]? | select(.field.name == "Review Level") | .name'
```
The mutation echoes the updated option name so you can confirm it stuck. Clean up the temp file.
