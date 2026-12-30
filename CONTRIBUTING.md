# Contributing to PaperPi

Thank you for helping. There are two ways:

- **[Report a problem or suggest an idea](#report-a-problem-or-suggest-an-idea).** No code needed.
- **[Change the code or the manual](#before-you-start-a-change)** yourself.

The maintainer is [txoof](https://github.com/txoof).

## Report a problem or suggest an idea

You don't need to write code or know how PaperPi is built. You do that in an **issue**: a page on GitHub where a problem or an idea is written down and talked about. Some projects call it a ticket.

1. Make a free [GitHub account](https://github.com/signup) if you don't have one, and log in.
2. [Search the issues](https://github.com/txoof/PaperPi/issues) to see if yours is there already. If it is, add a comment to it.
3. If not, choose a form:

    | You want to | Form |
    |---|---|
    | say that something does not work | [Report a problem](https://github.com/txoof/PaperPi/issues/new?template=bug.yml) |
    | ask for something new, or a change | [Suggest an idea](https://github.com/txoof/PaperPi/issues/new?template=idea.yml) |
    | tell how your Waveshare screen works, or ask for a missing one | [Report on a screen](https://github.com/txoof/PaperPi/issues/new?template=screen-report.yml) |
    | something else, such as a question | [Empty issue](https://github.com/txoof/PaperPi/issues/new) |

4. Fill in what you know and press the button to create it. A few plain sentences are enough.

Everyone can read an issue, so leave out passwords, API keys and private addresses. The maintainer adds the labels, the Area and the milestone (a group of issues planned together); you don't have to. Answers appear on the issue, and GitHub tells you about them.

## Before you start a change

These are the rules for everyone who changes PaperPi: people and AI agents. You don't need write access to the repository. You work in a **fork** (your own copy of the repository on GitHub) and send your change as a **pull request** (PR: a request to add your change to PaperPi).

- **GitHub [Issues](https://github.com/txoof/PaperPi/issues) are the only to-do list.** Every change starts from an issue. Find one, or [open a new one](#report-a-problem-or-suggest-an-idea).
- Only a small fix, such as a typo, needs no issue.
- For bigger work, talk it over in the issue first. New design work is discussed with txoof there.
- Each planned issue has an **Area**: the folders it is allowed to change (see the [area map](#area-map)). If yours has none yet, ask in the issue.
- **Do not start** an issue that someone is already working on (it has the `in-progress` label, or a comment that says so), or whose Area overlaps such an issue.
- **Comment on the issue to say you are working on it.** If you stop before it is finished, say so in another comment.
- Dependabot (GitHub's bot for dependency updates) opens update PRs without an issue. Don't claim or change them; txoof reviews and merges them.

## Set up

1. Fork [txoof/PaperPi](https://github.com/txoof/PaperPi) on GitHub.
2. Clone (download) your fork, and add the original repository under the name `upstream`:

    ```bash
    git clone https://github.com/<your-name>/PaperPi.git
    cd PaperPi
    git remote add upstream https://github.com/txoof/PaperPi.git
    git fetch upstream
    ```

3. Make a branch (a separate line of work) for your change. Never work directly on `main`.

    ```bash
    git switch -c <short-name> upstream/main
    ```

4. Install Python and the packages: see [Running from source](docs/development.md#set-up).

## Make your change

- **Write plainly:** in code comments, documentation, issues and PRs. No metaphors, figures of speech or jargon. Explain a technical term the first time you use it.
- **Do not copy code from v1**, the old PaperPi. It is on branch `v1` (tag `v1-final`); read it to understand how something behaved, then write new code. Good ideas are carried over through the [v1 inventory](docs/v1-inventory.md) and design notes (milestone M1), not by copying.
- **Update the specification in the same PR** when you change how a part works. The specifications in [`docs/specs/`](docs/specs/) describe for people how each part works now: present tense, what the code does today; no options, status lines, dates or issue numbers. The old design notes in `docs/history/decisions/` are kept for history only and are not updated.
- Plain `.py` files only. No Jupyter notebooks.
- Add or update tests for what you change.
- To write a plugin, see [Writing a plugin](docs/writing-plugins.md).

### The display library, epdlib

[`txoof/epdlib`](https://github.com/txoof/epdlib) is the display and layout library PaperPi uses. It is developed alongside PaperPi. **Changes to rendering or screen drivers go there, not here.**

PaperPi gets epdlib from PyPI (the Python package index). `uv.lock` fixes its exact version, so CI (the automatic checks on GitHub) and every install use the same code. When PaperPi needs a newer epdlib, it is released on PyPI first (epdlib's [`docs/releasing.md`](https://github.com/txoof/epdlib/blob/main/docs/releasing.md)). Then the PR that needs it raises the lowest version in `pyproject.toml` and runs `uv lock --upgrade-package epdlib`.

### Shared files

`pyproject.toml`, `uv.lock`, `.python-version`, `.github/` and the config schema (the settings the config file may contain: `src/paperpi/config.py`, and `PluginEntry` in `src/paperpi/plugin.py`) are used by everyone, so take care when changing them.

- A PR may change `pyproject.toml`, `uv.lock` and the config schema when its own work needs it (for example a new dependency or setting), so related changes stay together. First look through the [open PRs](https://github.com/txoof/PaperPi/pulls) to check that no other one changes them (the **Files changed** tab shows its files).
- The other shared files are changed only in their own small issue.

### Area map

| Area | Folders |
|---|---|
| core | `src/paperpi/` (except the folders below) |
| web | `src/paperpi/web/` |
| `plugins/<name>` | `src/paperpi/plugins/<name>/` |
| install | `install/` |
| docs | `docs/`, `mkdocs.yml` and `mkdocs_hooks.py` (the manual website), `README.md`, `CONTRIBUTING.md` |
| bench | `bench/` (test programs that are not part of the app, e.g. the M2 driver test round) |
| ci | `.github/`, `pyproject.toml`, `uv.lock`, `.python-version` |

This map grows as the code grows. Update it in the same PR that adds a new area.

## Test

```bash
uv run pytest -n auto      # all tests, on every processor core
uv run ruff check .        # check the code's style
uv run ruff format .       # fix the code's layout
```

- While working, run only the tests of the files you changed. Run all of them once before the first push of a PR.
- Tests that need a real screen are marked `@pytest.mark.hardware`. They are skipped by default; run them on a Raspberry Pi with `uv run pytest -m hardware`.
- Not everyone has Linux or a Raspberry Pi. **Say in the PR what you could not run.** CI runs the style checks and all tests except the hardware tests on every PR that changes code, and again on every merge to `main`. It also builds the manual; a broken link makes that check fail.

## Open a pull request

- **One PR per task, unless the task is too big.** A task is one piece of work that may cover several issues (for example all design notes of a milestone, or a whole test round). Group them in one PR: every PR costs txoof review time.
- Base every PR on `main`. Open it as a draft while work continues, and mark it ready when it is done.
- Link the issues: `Closes #<a>, closes #<b>`. A part that doesn't finish an issue says "Part of #<n>".
- Fill in the PR template, including test results, and images from before and after for anything visual.

### Size of a PR

- **Aim for 300–600 changed lines** (code, tests and documentation together; images don't count). Above about 800 lines, split the work: 800 is a guideline and an upper bound, so a PR may go a little over it, but never much. Below that, keep a task in one PR.
- **Each PR does one thing that works on its own**, with its tests and documentation. `main` is never left half-built.
- **A small fix on its own** (a typo, one line) is welcome from outside contributors. Maintainers and their agents put it in their next related PR instead.
- **No stacked PRs** (a PR based on another PR's branch): they cost extra merges and conflict fixes. Split a task into parts that each go straight to `main`, one after the other.
- **Plan the split before coding**, and list the planned PRs in the issue. One issue may need several PRs.
- **Review fixes:** small fixes go into the same PR. Fixes that add a new feature go into a follow-up PR, so the first one doesn't keep growing.
- See the size with `git diff --shortstat upstream/main...HEAD`.

## Review

- Every PR is reviewed for code quality, unit tests, security and documentation. The findings are posted as comments on the PR. Fix them, or explain in a reply why not.
- If this is your first PR to PaperPi, CI may start only after the maintainer approves it.
- Maintainers may push small fixes to your PR's branch, if you leave **Allow edits by maintainers** switched on.
- **Only txoof approves and merges.**

## Secrets

Never put secrets (passwords, API keys, tokens) or private data (such as your email address) in issues, PRs, logs or test data. Check log lines and config files before you paste them.
