# Contributing

Thanks for wanting to help! This project is a Windows desktop app: a local Python HTTP server, a WebView2 window, and a web UI served from `src/gui/webapp/web/`.

## Before you start

- Read the [README](README.md) for the user-facing overview.
- Search existing issues and pull requests — someone may already be working on your idea.
- For security vulnerabilities, use the private reporting link in [SECURITY.md](SECURITY.md) instead of a public issue.

## Set up a development environment

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe gui.py
```

`run.bat` does the same setup automatically. You need Python 3.11+ and ideally FFmpeg available for conversion tests.

## Run the tests

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -t .
```

All tests must pass before a pull request can be merged. Tests use `unittest` and a temporary app-data directory — never point tests at your real recordings or cookies.

## Making changes

- Keep changes focused. One bug fix or one feature per pull request is easiest to review.
- Match the existing style: plain standard-library Python where possible, no new heavy dependencies without discussion.
- Never commit secrets: cookies, session tokens, webhook URLs, signing certificates, or personal data.
- If you change the web UI, update the relevant UI test in `tests/` as well.
- If you change user-facing behaviour, update the README.

## Pull requests

1. Fork the repository and create a branch from `main`.
2. Make your change and run the tests.
3. Fill in the pull request template: what changed, why, and how you tested it.
4. Be responsive to review feedback — maintainers may ask for adjustments.

## Reporting bugs

Use the **Bug report** issue template and include:

- Your app version (shown at the bottom-left of the app).
- Windows version.
- Steps to reproduce and what you expected.
- A short Activity log excerpt — **remove any cookies or tokens first**.

## Feature requests

Use the **Feature request** template and explain the problem you are trying to solve, not just the solution you have in mind.

## Releases

Maintainers publish releases by bumping the version in `pyproject.toml`, `version_info.txt` and `src/utils/enums.py`, then pushing a `vX.Y.Z` tag. CI builds the Windows zip and attaches it to the GitHub release. Release notes live in `docs/releases/<tag>.md`.
