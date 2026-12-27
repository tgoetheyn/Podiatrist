"""Shared helpers: subprocess, terminal output, version parsing, update lock."""

import fcntl
import os
import re
import subprocess
import sys

RESET = '\033[0m'
COLORS = {
    'red': '\033[0;31m',
    'green': '\033[0;32m',
    'yellow': '\033[1;33m',
    'blue': '\033[0;34m',
    'cyan': '\033[0;36m',
    'bold': '\033[1m',
    'dim': '\033[2m',
}


class Out:
    """Terminal output with optional ANSI colors (auto-disabled when not a tty)."""

    def __init__(self, color=None):
        if color is None:
            color = sys.stdout.isatty() and os.environ.get('TERM') != 'dumb'
        self.color = color

    def _c(self, text, *styles):
        if not self.color:
            return text
        return ''.join(COLORS[s] for s in styles) + text + RESET

    def line(self, text='', *styles):
        print(self._c(text, *styles))

    def info(self, text):
        self.line(text)

    def dim(self, text):
        self.line(text, 'dim')

    def ok(self, text):
        self.line('[OK] ' + text, 'green')

    def warn(self, text):
        self.line('[ !!] ' + text, 'yellow')

    def error(self, text):
        self.line('[XX] ' + text, 'red')

    def header(self, text):
        self.line('')
        self.line('=' * 60, 'bold')
        self.line(text, 'cyan', 'bold')
        self.line('=' * 60, 'bold')


def run(cmd, cwd=None, timeout=None):
    """Run a command and capture its output. Returns a CompletedProcess."""
    try:
        return subprocess.run(cmd, cwd=cwd, timeout=timeout,
                              capture_output=True, text=True)
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, '', f'{cmd[0]}: not found')


def run_stream(cmd, out, cwd=None, prefix='    '):
    """Run a command, streaming combined output via out.dim(). Returns exit code."""
    try:
        proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
    except FileNotFoundError:
        out.error(f'{cmd[0]}: not found')
        return 127
    for line in proc.stdout:
        out.dim(prefix + line.rstrip('\n'))
    return proc.wait()


# ---------- version helpers (ported from update_compose.sh) ----------

_VERSION_RE = re.compile(r'[0-9]+(?:\.[0-9]+)+')


def version_of(text):
    """'v10.10.3ubu2404-ls45' -> '10.10.3' ('' when there is no dotted number)."""
    if not text:
        return ''
    m = _VERSION_RE.search(text)
    return m.group(0) if m else ''


def _ver_key(version):
    return [int(part) for part in version.split('.')]


def newer(a, b):
    """True if version a is newer than version b (sort -V semantics)."""
    if not a or not b or a == b:
        return False
    return _ver_key(a) > _ver_key(b)


class UpdateLock:
    """Advisory lock so two updates (manual + scheduled) never run at once."""

    def __init__(self, path):
        self.path = path
        self._fd = None

    def acquire(self):
        self._fd = open(self.path, 'w')
        try:
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._fd.close()
            self._fd = None
            return False
        self._fd.write(str(os.getpid()))
        self._fd.flush()
        return True

    def release(self):
        if self._fd:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
            self._fd.close()
            self._fd = None
