# Podiatrist agent instructions

## Project shape

- Podiatrist is a self-hosted Podman update dashboard. Runtime code is Python 3.9+ using only the standard library; the web UI is vanilla JavaScript and CSS.
- Preserve the `podman-mgmt`, `podman-mgmt-web`, `podman_mgmt`, and generated systemd unit names for backward compatibility, even though the public brand is Podiatrist.
- Keep changes minimal. Read the affected module, its callers, and relevant tests before editing.

## Public repository and privacy

- This is a public repository. Never commit or print real `config.json`, `.webgui_auth.json`, `history.db`, logs, webhook URLs, API tokens, password hashes, private host paths, private IP addresses, or other runtime data.
- Use `config.example.json` and temporary synthetic fixtures for examples and tests.
- `scripts/test-install.sh` and `docs/DEVELOPMENT.md` are local-only tools excluded through `.git/info/exclude`; do not track them unless the user explicitly changes that arrangement.
- Automated tests belong in the root `test/` directory and must be sanitized enough to run safely in public CI.

## Development and testing

- Run backend tests with `python3 -m unittest discover -s test -p 'test_backend.py' -v`.
- Browser tests use Playwright Chromium and are named `test_*browser.py`. Install Playwright and Chromium before running them; they skip cleanly when Playwright is unavailable.
- Tests must use temporary directories and mocked Podman, systemd, GitHub, Discord, and network services. Never run tests against real containers, images, credentials, schedules, or the live service.
- The existing installation is managed separately from this repository. When the user requests installation testing, use the local `scripts/test-install.sh` with the user-provided installation path. It copies Git-tracked files, so stage new files first.
- Never restart the live service without explicit authorization for that restart.

## Before finishing

- Run the relevant backend and browser tests, Python compilation, JSON validation, and `git diff --check`.
- Review the diff and scan tracked files for real secrets or host-specific fingerprints.
- The user handles commits and pushes unless explicitly asked otherwise.
