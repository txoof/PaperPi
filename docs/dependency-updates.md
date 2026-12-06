# Dependency updates

PaperPi uses other people's packages (dependencies), such as fastapi and Pillow, and GitHub tools in its workflows. **Dependabot**, a GitHub bot, checks for new versions once a month and opens two pull requests (settings: `.github/dependabot.yml`):

- **Python packages**: changes only `uv.lock`, the file that fixes the exact version of every package.
- **GitHub Actions**: changes the versions of the tools in `.github/workflows/`.

Each pull request lists every update in a table: the package, the old version and the new version.

## Each month

1. **Merge the GitHub Actions pull request first.** It is small and only changes the tools CI uses, so it shows straight away whether CI itself still works.
2. **Wait for CI** on the Python packages pull request. Dependabot moves it onto the new `main` by itself after the first merge, and CI runs again.
3. **Read the version table** (see below). For most months, nothing in it needs more than a green CI.
4. **Merge** when CI is green.

Green CI means the style check, all tests and the package build passed on GitHub's computers (and the manual's build, when a workflow file changed).

## What needs a closer look

| In the table | What to do |
|---|---|
| Only the last or middle number changes (`2.14.3` → `2.14.4`, `9.8.0` → `9.9.0`) | Green CI is enough. |
| The first number changes (`2.x` → `3.x`) | Read the package's release notes (linked in the pull request) for removed or changed features. |
| A package still at `0.x` (fastapi, for example) | Any update may change things, but the tests cover these well: green CI is enough. |
| epdlib, Pillow (drawing), or spidev and gpiod (the screen's connection) | Also run the Pi check below. |

## The Pi check

CI runs on normal PCs, never on a Raspberry Pi and never with a real screen. Run this check for the risky updates above, and always [before a release](releasing.md).

**Tests on the Pi**, in your copy of the repository (`<n>` is the pull request's number):

```bash
gh pr checkout <n>
uv sync
uv run pytest -n auto
uv run pytest -m hardware
git switch main
uv sync
```

The hardware tests need the screen connected.

**PaperPi as users run it**, on a Pi with PaperPi installed. `gh pr view <n> --json headRefName --jq .headRefName` gives the pull request's branch name:

```bash
sudo paperpi-install update --ref <branch>
```

Look at the screen for a few minutes and open the web interface. Then go back to the newest release:

```bash
sudo paperpi-install update
```

## When CI fails

First find out whether the update caused it.

1. **Run CI on `main`**: on GitHub, Actions → CI → "Run workflow", branch `main`. CI also runs on `main` by itself every Monday at 04:00 UTC.
2. **If `main` fails the same way**, the cause is not the update. It is usually a change on GitHub's computers (a newer tool or system version). Fix it in a normal issue and pull request. After that is merged, comment on the Dependabot pull request:

    ```
    @dependabot rebase
    ```

    Dependabot moves it onto the new `main` and CI runs again.

3. **If only the Dependabot pull request fails**, the update caused it. Either fix PaperPi's code in a normal issue and pull request (then `@dependabot rebase`), or tell Dependabot to leave that update out. For one package of the group, comment one of:

    ```
    @dependabot ignore <package> minor version
    @dependabot ignore <package> major version
    @dependabot ignore <package>
    ```

    Dependabot makes the pull request again without it. `@dependabot unignore <package>` undoes this.

Agents never change Dependabot pull requests; only txoof reviews and merges them.
