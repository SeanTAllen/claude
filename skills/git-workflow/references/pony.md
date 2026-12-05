# Pony profile

If a ponyc checkout is neither on `main` nor on your own branch, stop and ask Sean. Building LLVM from scratch takes a long time and uses substantial CPU and memory. Never clone ponyc to get around an occupied checkout or create a worktree for it, including through a subagent's worktree isolation option.

Repositories in the `ponylang` and `seantallen-org` organizations allow only squash merges. After the PR has merged, use `git branch -D` to remove the local branch. Git can report that a squash-merged branch still has unmerged commits.

For a batch of PRs you own, open up to the agreed limit, wait for green checks, squash-merge those PRs, then start the next batch. The limit applies to PRs from opening through merge.

Leave the `discuss during sync` label on an issue or PR when editing it. Automation adds it to put the item on a meeting agenda. Continue the work regardless of that label.
