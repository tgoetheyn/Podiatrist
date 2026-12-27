"""SQLite job history and the shared update-job runner.

Update runs from the CLI, systemd timers and web GUI are recorded in
``history.db`` next to the podman-mgmt entry point. Set
PODMAN_MGMT_HISTORY_DB to override the path. The database contains jobs,
per-target results and individual log lines; live configuration remains in
config.json for compatibility with the CLI and systemd units.

History writes are best-effort: a database failure is reported but never
prevents an update from running.
"""

import json
import os
import secrets
import sqlite3
import time

from .config import MGMT_DIR
from .discovery import resolve_targets
from .update import Updater, RESULT_BLOCKED, RESULT_FAILED, RESULT_WARN
from .util import Out, UpdateLock

DEFAULT_DB_PATH = os.path.join(MGMT_DIR, 'history.db')
DEFAULT_LOCK_PATH = os.path.join(MGMT_DIR, '.update.lock')
HISTORY_DAYS = 30

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    public_id TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL,
    schedule_name TEXT,
    status TEXT NOT NULL,
    started_at REAL NOT NULL,
    finished_at REAL,
    dry_run INTEGER NOT NULL DEFAULT 0,
    force INTEGER NOT NULL DEFAULT 0,
    strict INTEGER NOT NULL DEFAULT 0,
    prune INTEGER NOT NULL DEFAULT 1,
    requested_targets TEXT NOT NULL DEFAULT '[]',
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_started_at ON jobs(started_at);

CREATE TABLE IF NOT EXISTS job_targets (
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    target_type TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    position INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (job_id, name)
);

CREATE TABLE IF NOT EXISTS job_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    line_no INTEGER NOT NULL,
    created_at REAL NOT NULL,
    target_name TEXT,
    line TEXT NOT NULL,
    styles TEXT NOT NULL DEFAULT '[]',
    UNIQUE (job_id, line_no)
);
CREATE INDEX IF NOT EXISTS idx_job_logs_job ON job_logs(job_id, line_no);
"""


class JobStore:
    """SQLite-backed job history. Connections are short-lived except per run."""

    def __init__(self, path=None):
        self.path = (path or os.environ.get('PODMAN_MGMT_HISTORY_DB')
                     or DEFAULT_DB_PATH)
        self._initialize()

    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys = ON')
        conn.execute('PRAGMA busy_timeout = 30000')
        return conn

    def _initialize(self):
        parent = os.path.dirname(self.path)
        if parent and not os.path.isdir(parent):
            raise OSError(f'Database directory does not exist: {parent}')
        if not os.path.exists(self.path):
            fd = os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600)
            os.close(fd)
        conn = self._connect()
        try:
            conn.execute('PRAGMA journal_mode = WAL')
            conn.executescript(SCHEMA)
            conn.commit()
        finally:
            conn.close()
        self._secure_files()

    def _secure_files(self):
        for path in (self.path, self.path + '-wal', self.path + '-shm'):
            try:
                os.chmod(path, 0o600)
            except FileNotFoundError:
                pass

    def start_job(self, public_id, source, schedule_name, targets, options,
                  on_error=None):
        conn = self._connect()
        try:
            cursor = conn.execute(
                """INSERT INTO jobs
                   (public_id, source, schedule_name, status, started_at,
                    dry_run, force, strict, prune, requested_targets)
                   VALUES (?, ?, ?, 'running', ?, ?, ?, ?, ?, ?)""",
                (public_id, source, schedule_name, time.time(),
                 int(bool(options.get('dry_run'))),
                 int(bool(options.get('force'))),
                 int(bool(options.get('strict'))),
                 int(bool(options.get('prune', True))),
                 json.dumps(list(targets))))
            conn.commit()
        except Exception:
            conn.close()
            raise
        return JobRun(conn, cursor.lastrowid, options, targets, on_error)

    def list_jobs(self, days=HISTORY_DAYS):
        """Return jobs started within the requested number of days."""
        days = max(1, int(days))
        cutoff = time.time() - days * 86400
        conn = self._connect()
        try:
            rows = conn.execute(
                """SELECT j.*,
                          (SELECT COUNT(*) FROM job_logs l
                           WHERE l.job_id = j.id) AS log_count
                   FROM jobs j
                   WHERE j.started_at >= ?
                   ORDER BY j.started_at DESC, j.id DESC""",
                (cutoff,)).fetchall()
            return [self._job_dict(conn, row) for row in rows]
        finally:
            conn.close()

    def get_job(self, job_id):
        """Return one job with target results and all captured log lines."""
        conn = self._connect()
        try:
            row = conn.execute(
                """SELECT j.*,
                          (SELECT COUNT(*) FROM job_logs l
                           WHERE l.job_id = j.id) AS log_count
                   FROM jobs j WHERE j.id = ?""",
                (job_id,)).fetchone()
            if row is None:
                return None
            job = self._job_dict(conn, row)
            logs = conn.execute(
                """SELECT line_no, created_at, target_name, line, styles
                   FROM job_logs WHERE job_id = ? ORDER BY line_no""",
                (job_id,)).fetchall()
            job['logs'] = [{
                'line_no': log['line_no'],
                'created_at': log['created_at'],
                'target_name': log['target_name'],
                'line': log['line'],
                'styles': json.loads(log['styles'] or '[]'),
            } for log in logs]
            return job
        finally:
            conn.close()

    def _job_dict(self, conn, row):
        targets = conn.execute(
            """SELECT name, target_type, status, position
               FROM job_targets WHERE job_id = ? ORDER BY position, name""",
            (row['id'],)).fetchall()
        try:
            requested = json.loads(row['requested_targets'] or '[]')
        except json.JSONDecodeError:
            requested = []
        finished = row['finished_at']
        return {
            'id': row['id'],
            'run_id': row['public_id'],
            'source': row['source'],
            'schedule_name': row['schedule_name'],
            'status': row['status'],
            'started_at': row['started_at'],
            'finished_at': finished,
            'duration_seconds': (max(0, finished - row['started_at'])
                                 if finished is not None else None),
            'dry_run': bool(row['dry_run']),
            'force': bool(row['force']),
            'strict': bool(row['strict']),
            'prune': bool(row['prune']),
            'requested_targets': requested,
            'error': row['error'],
            'log_count': row['log_count'],
            'targets': [{
                'name': target['name'],
                'type': target['target_type'],
                'status': target['status'],
                'position': target['position'],
            } for target in targets],
        }


class JobRun:
    """One open database writer for a running update job."""

    def __init__(self, conn, job_id, options, requested_targets, on_error=None):
        self.conn = conn
        self.job_id = job_id
        self.options = dict(options)
        self.requested_targets = list(requested_targets)
        self.on_error = on_error
        self.targets = []
        self.target_results = {}
        self.line_no = 0
        self.available = True

    def _disable(self, error):
        if not self.available:
            return
        self.available = False
        try:
            self.conn.close()
        except sqlite3.Error:
            pass
        if self.on_error:
            try:
                self.on_error(error)
            except Exception:
                pass

    def set_options(self, options, requested_targets):
        self.options = dict(options)
        self.requested_targets = list(requested_targets)
        if not self.available:
            return
        try:
            self.conn.execute(
                """UPDATE jobs SET dry_run = ?, force = ?, strict = ?,
                   prune = ?, requested_targets = ? WHERE id = ?""",
                (int(bool(self.options.get('dry_run'))),
                 int(bool(self.options.get('force'))),
                 int(bool(self.options.get('strict'))),
                 int(bool(self.options.get('prune', True))),
                 json.dumps(self.requested_targets), self.job_id))
            self.conn.commit()
        except sqlite3.Error as e:
            self._disable(e)

    def set_targets(self, targets):
        self.targets = [{'name': target.name, 'type': target.type}
                        for target in targets]
        if not self.available:
            return
        try:
            for position, target in enumerate(self.targets):
                self.conn.execute(
                    """INSERT OR REPLACE INTO job_targets
                       (job_id, name, target_type, status, position)
                       VALUES (?, ?, ?, 'running', ?)""",
                    (self.job_id, target['name'], target['type'], position))
            self.conn.commit()
        except sqlite3.Error as e:
            self._disable(e)

    def target_finished(self, name, result):
        self.target_results[name] = result
        if not self.available:
            return
        try:
            self.conn.execute(
                'UPDATE job_targets SET status = ? WHERE job_id = ? AND name = ?',
                (result, self.job_id, name))
            self.conn.commit()
        except sqlite3.Error as e:
            self._disable(e)

    def log(self, line, styles=(), target_name=None):
        if not self.available:
            return
        self.line_no += 1
        try:
            self.conn.execute(
                """INSERT INTO job_logs
                   (job_id, line_no, created_at, target_name, line, styles)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (self.job_id, self.line_no, time.time(), target_name,
                 str(line), json.dumps(list(styles))))
            self.conn.commit()
        except sqlite3.Error as e:
            self._disable(e)

    def finish(self, status, results, unknown, error):
        if not self.available:
            return
        merged = dict(self.target_results)
        merged.update(results or {})
        try:
            for position, target in enumerate(self.targets):
                result = merged.get(target['name'])
                if result is None:
                    result = 'failed' if status == 'failed' else 'unknown'
                self.conn.execute(
                    """UPDATE job_targets SET status = ?, position = ?
                       WHERE job_id = ? AND name = ?""",
                    (result, position, self.job_id, target['name']))
            for offset, name in enumerate(unknown or []):
                self.conn.execute(
                    """INSERT OR REPLACE INTO job_targets
                       (job_id, name, target_type, status, position)
                       VALUES (?, ?, NULL, 'unknown', ?)""",
                    (self.job_id, name, len(self.targets) + offset))
            self.conn.execute(
                """UPDATE jobs SET status = ?, finished_at = ?, error = ?,
                   dry_run = ?, force = ?, strict = ?, prune = ?,
                   requested_targets = ? WHERE id = ?""",
                (status, time.time(), error,
                 int(bool(self.options.get('dry_run'))),
                 int(bool(self.options.get('force'))),
                 int(bool(self.options.get('strict'))),
                 int(bool(self.options.get('prune', True))),
                 json.dumps(self.requested_targets), self.job_id))
            self.conn.commit()
        except sqlite3.Error as e:
            self._disable(e)

    def close(self):
        self.available = False
        try:
            self.conn.close()
        except sqlite3.Error:
            pass


class NullJobRun:
    """No-op job used when the history database is unavailable."""

    def set_options(self, *args):
        pass

    def set_targets(self, *args):
        pass

    def target_finished(self, *args):
        pass

    def log(self, *args):
        pass

    def finish(self, *args):
        pass

    def close(self):
        pass


class JobOutput(Out):
    """Tee terminal/SSE output into the job log and track the current target."""

    def __init__(self, out, job):
        super().__init__(color=getattr(out, 'color', False))
        self.out = out
        self.job = job
        self.target_name = None

    def line(self, text='', *styles):
        self.out.line(text, *styles)
        self.job.log(text, styles, self.target_name)

    def set_target(self, name):
        self.target_name = name

    def target_finished(self, name, result):
        self.job.target_finished(name, result)


class UpdateFailure(Exception):
    pass


def overall_status(results, unknown=(), error=None):
    values = list((results or {}).values())
    if error or unknown or RESULT_FAILED in values:
        return 'failed'
    if RESULT_BLOCKED in values:
        return 'blocked'
    if RESULT_WARN in values:
        return 'warn'
    return 'ok' if values else 'failed'


def execute_update(cfg, out, targets_args, want_all=False, dry_run=False,
                   check_only=False, force=False, strict=False, no_prune=False,
                   schedule_name=None, source='cli', run_id=None,
                   job_store=None, lock_path=None):
    """Run an update and record its complete lifecycle in the job database.

    Returns a dict with run_id, status, results, unknown targets, error, ok and
    the CLI-compatible exit_code. Expected failures are logged and returned
    rather than raised.
    """
    run_id = run_id or secrets.token_hex(8)
    targets_args = list(targets_args)
    dry_run = bool(dry_run or check_only)
    prune = not no_prune
    options = {
        'dry_run': dry_run,
        'force': bool(force),
        'strict': bool(strict),
        'prune': prune,
    }

    def requested_targets():
        if want_all:
            return ['*']
        return list(targets_args)

    try:
        store = job_store or JobStore()
        job = store.start_job(
            run_id, source, schedule_name, requested_targets(), options,
            on_error=lambda e: out.warn(f'Job history disabled: {e}'))
    except Exception as e:
        out.warn(f'Job history unavailable: {e}')
        job = NullJobRun()

    job_out = JobOutput(out, job)
    results = {}
    unknown = []
    error = None
    status = 'failed'
    lock = None

    try:
        if schedule_name:
            sched = cfg.schedules.get(schedule_name)
            if not sched:
                raise UpdateFailure(f"Schedule '{schedule_name}' not found")
            job_out.info(f"Running schedule '{schedule_name}'")
            if not targets_args:
                targets_args = list(sched.get('targets', ['*']))
            dry_run = dry_run or sched.get('dry_run', False)
            force = force or sched.get('force', False)
            strict = strict or sched.get('strict', False)
            prune = prune and bool(sched.get('prune', True))
            options.update(dry_run=bool(dry_run), force=bool(force),
                           strict=bool(strict), prune=prune)
            job.set_options(options, requested_targets())

        lock = UpdateLock(lock_path or DEFAULT_LOCK_PATH)
        if not lock.acquire():
            raise UpdateFailure(
                'Another podman-mgmt update is already running (lock held)')

        targets, unknown = resolve_targets(cfg, targets_args, want_all)
        for name in unknown:
            job_out.error(f'Unknown target: {name}')
        if not targets:
            raise UpdateFailure('No targets selected')

        job.set_targets(targets)
        updater = Updater(cfg, job_out, dry_run=dry_run,
                          check_only=check_only, force=force, strict=strict,
                          prune=prune)
        results = updater.update_all(targets)
        lock.release()
        lock = None

        job_out.line('')
        job_out.line('Result', 'bold')
        styles = {'ok': 'green', 'warn': 'yellow',
                  'blocked': 'red', 'failed': 'red'}
        for name, result in results.items():
            line = f'  {result:8s} {name}'
            if result in styles:
                job_out.line(line, styles[result])
            else:
                job_out.line(line)
        status = overall_status(results, unknown)
    except UpdateFailure as e:
        error = str(e)
        job_out.error(error)
    except Exception as e:
        error = str(e)
        job_out.error(f'Unexpected error: {e}')
    finally:
        if lock is not None:
            lock.release()
        job.finish(status, results, unknown, error)
        job.close()

    exit_code = 0 if status in ('ok', 'warn') else 1
    return {
        'run_id': run_id,
        'status': status,
        'results': results,
        'unknown': unknown,
        'error': error,
        'ok': exit_code == 0,
        'exit_code': exit_code,
    }
