# Podiatrist tests

All tests use synthetic data, temporary directories, and mocked external services. They do not require Podman, systemd, real GitHub/Discord credentials, or access to the existing installation.

## Backend

Python 3.9+ and the standard library are sufficient:

```bash
python3 -m unittest discover -s test -p 'test_backend.py' -v
```

## Browser

Install the test-only browser dependency and Chromium:

```bash
python3 -m pip install -r test/requirements.txt
python3 -m playwright install chromium
python3 -m unittest discover -s test -p 'test_*browser.py' -v
```

The secure-browser test also requires `openssl` to create a temporary certificate. The LAN-cookie test uses the machine's non-loopback IPv4 address and skips when none is available. Browser tests skip cleanly when Playwright is not installed.

## Complete local suite

```bash
python3 -m unittest discover -s test -v
```

`scripts/test-install.sh` is a separate local-only installation sync tool and is intentionally not part of the public automated suite.
