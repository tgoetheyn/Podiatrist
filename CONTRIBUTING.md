# Contributing to Podiatrist

Thanks for improving Podiatrist. Keep changes focused and include tests for behavior changes.

## Development setup

Requirements are Python 3.9+, Podman, and systemd; Compose targets also require `podman-compose`. The application runtime uses only the Python standard library.

```bash
git clone https://github.com/tgoetheyn/Podiatrist.git
cd Podiatrist
cp config.example.json config.json
./podman-mgmt list
./podman-mgmt-web --host 127.0.0.1 --port 9449
```

Open `http://localhost:9449`, rather than `http://127.0.0.1`, for persistent local login in Chromium.

Use synthetic configuration and temporary directories. Never place real credentials, webhook URLs, tokens, private host data, logs, or runtime databases in the repository or a public issue.

## Project conventions

- Runtime Python must remain compatible with Python 3.9 and use only the standard library.
- The web UI uses vanilla JavaScript and CSS; do not add a frontend build system for small changes.
- Preserve the compatibility executable, package, and systemd unit names documented in the README.
- Read affected callers and tests before editing. Keep diffs minimal and match existing style.
- See [AGENTS.md](AGENTS.md) for repository-specific agent instructions.

## Tests

Run the backend suite:

```bash
python3 -m unittest discover -s test -p 'test_backend.py' -v
```

Install the pinned test-only browser dependency and Chromium, then run browser tests:

```bash
python3 -m pip install -r test/requirements.txt
python3 -m playwright install chromium
python3 -m unittest discover -s test -p 'test_*browser.py' -v
```

Tests must use temporary directories and mocked Podman, systemd, GitHub, Discord, and network services. Do not run them against real containers, images, credentials, schedules, or a live installation. See [test/README.md](test/README.md) for details.

Before submitting, also run:

```bash
python3 -m py_compile podman-mgmt podman-mgmt-web podman_mgmt/*.py test/test_*.py
python3 -m json.tool config.example.json > /dev/null
git diff --check
```

## Pull requests

Use the pull request template, explain the behavior change and compatibility impact, and list the checks you ran. CI runs backend tests on Python 3.9 and 3.12 and browser tests on Python 3.12.

By contributing, you agree that your contributions are distributed under the project's [MIT License](LICENSE).
