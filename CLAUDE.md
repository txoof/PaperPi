# Working on PaperPi v2 as an agent

[CONTRIBUTING.md](CONTRIBUTING.md) holds the contribution rules. Every agent must follow them. Claude Code loads that file through the line below; other agents must open it.

@CONTRIBUTING.md

This file adds what applies only to agents working in the maintainer's (txoof's) setup. Where the two files differ, this one applies. Skip "Set up" in CONTRIBUTING.md: use a worktree (see below), push your branch to `origin`, and read `upstream/main` as `origin/main`.

## Guiding the maintainer
When guiding txoof through manual steps, give one short step at a time.

## Claiming issues
- Every issue an agent works on is in a milestone.
- Check which issues are claimed, and their Areas, before you start:
  ```bash
  gh issue list --label in-progress
  ```
- **Claim the issues of a task before starting** (every issue the task covers):
  ```bash
  gh issue edit <n> --add-label in-progress
  gh issue comment <n> --body "claimed by PaperPi-<task-name>"
  ```
  Then move its card on the project board to **In Progress** (see "Project board" below).
- **Release a claim** when the PR is merged (GitHub closes the issue) or when you stop working on it:
  ```bash
  gh issue edit <n> --remove-label in-progress
  gh issue comment <n> --body "released: <reason>"
  ```
  If you stop without finishing, move its card back to **Todo**.

## Project board
All PaperPi and epdlib work is shown on one board, where each issue or PR is a card (one entry on the board) in a column: https://github.com/users/txoof/projects/4 (columns Todo, In Progress, In Review, Done).
- PaperPi issues and PRs are added to the board automatically. epdlib issues and PRs are not (GitHub's free plan allows automatic adding from one repo only); see epdlib's CLAUDE.md.
- GitHub moves cards to **Done** when an issue is closed or a PR is merged. Agents move cards at the other steps:

| When | Set the issue (and its PR) to |
|---|---|
| You create an issue | Todo (automatic for PaperPi) |
| You claim it | In Progress |
| You open its PR | In Review |
| You release a claim without finishing | Todo |

Add or move a card (adding a card that is already on the board just returns it, so the same commands do both):
```bash
item=$(gh project item-add 4 --owner txoof --url <issue-or-PR-URL> --format json --jq .id)
gh project item-edit --project-id PVT_kwHOANmg6c4BlqOG --id "$item" \
  --field-id PVTSSF_lAHOANmg6c4BlqOGzhkWLj8 --single-select-option-id <column-id>
```
Column IDs: Todo `f75ad846`, In Progress `47fc9ee4`, In Review `b470c173`, Done `98236657`.

## Worktrees and branches
A worktree is a separate folder with its own copy of the repo, so several agents can work at the same time without touching each other's files.
- One worktree per task, on branch `<task-name>` (for a task with a single issue: `<n>-<short-name>`):
  ```bash
  git -C ~/src/PaperPi fetch origin
  git -C ~/src/PaperPi worktree add -b <task-name> ~/src/wt/PaperPi-<task-name> origin/main
  ```
- After the PR is merged, remove the worktree:
  ```bash
  git -C ~/src/PaperPi worktree remove ~/src/wt/PaperPi-<task-name>
  ```

## Shared files
To check that no other open PR changes `pyproject.toml`, `uv.lock` or the config schema, run this. It lists every PR that changes one of these files; for `plugin.py`, look whether it changes `PluginEntry`. Once your own PR is open, it shows up in this list too.
```bash
for n in $(gh pr list --json number --jq '.[].number'); do gh pr diff $n --name-only | grep -qxE 'pyproject.toml|uv.lock|src/paperpi/config.py|src/paperpi/plugin.py' && echo "PR $n"; done
```

## Local copy of epdlib
- To try out epdlib changes that are not released yet, install the local copy into your worktree (`uv pip install -e ~/src/epdlib`) and run commands with `uv run --no-sync ...` (for example `uv run --no-sync pytest`). A plain `uv run` puts the locked version back first. Never commit the local copy; `uv sync` undoes it.

## Pull requests
- Before coding a task that needs several PRs, show the planned PRs to txoof together with the design questions.
- Review agents check each PR (the points under "Review" in CONTRIBUTING.md) and post their findings as PR comments.
- **Agents never merge, never approve, and never push to `main`.** GitHub branch protection enforces this.

## Agent identity (on the development Pi)
Agents run as the GitHub account `txoof-bot`. This is set in `~/src/.claude/settings.json`, which is not part of this repo, so **start Claude Code from `~/src`**, not from inside a repo folder.
