"""Update engine for compose stacks and quadlet containers.

Combines update_compose.sh (compose stacks, breaking-change detection) and
update_containers.sh (quadlet containers) and adds health checks before and
after the update, dry-run mode and Discord notifications.
"""

from . import breaking, health, notify
from .discovery import discover_all, load_compose_details
from .util import run, run_stream

RESULT_OK = 'ok'
RESULT_WARN = 'warn'
RESULT_BLOCKED = 'blocked'
RESULT_FAILED = 'failed'


class Updater:
    def __init__(self, cfg, out, dry_run=False, check_only=False, force=False,
                 strict=False, prune=True):
        self.cfg = cfg
        self.out = out
        self.dry_run = dry_run
        self.check_only = check_only
        self.force = force
        self.strict = strict
        self.prune = prune
        self._previous_image_ids = {}
        self._cleanup_candidates = set()

    # ---------- public entry point ----------

    def update_all(self, targets):
        results = {}
        for target in targets:
            if hasattr(self.out, 'set_target'):
                self.out.set_target(target.name)
            try:
                result = self.update_target(target)
                results[target.name] = result
                if (self.prune and not self.dry_run and not self.check_only
                        and result in (RESULT_OK, RESULT_WARN)):
                    self._record_cleanup_candidates(target)
                if hasattr(self.out, 'target_finished'):
                    self.out.target_finished(target.name, result)
            finally:
                if hasattr(self.out, 'set_target'):
                    self.out.set_target(None)
        if self.prune and not self.dry_run and not self.check_only:
            self._cleanup_old_images()
        self._send_success_summary(results)
        return results

    def update_target(self, target):
        self.out.header(f'Updating {target.type} target: {target.name}')
        if target.type == 'compose' and not load_compose_details(target):
            self.out.error('Could not read compose config (podman-compose config failed)')
            return RESULT_FAILED
        pre = health.snapshot(target)
        self._report_health('before update', pre, baseline=None)
        if target.type == 'compose':
            return self._update_compose(target, pre)
        return self._update_quadlet(target, pre)

    # ---------- compose stacks ----------

    def _update_compose(self, target, pre):
        out = self.out
        images = target.images
        if not images:
            out.error('No images found in compose config')
            return RESULT_FAILED

        # Remember current image ids; what running containers actually use
        # takes priority over the local tag.
        old_ids = {img: breaking.image_id(img) for img in images}
        for cid in self._running_container_ids(target):
            r = run(['podman', 'inspect', '--format', '{{.ImageName}} {{.Image}}', cid])
            parts = r.stdout.split() if r.returncode == 0 else []
            if len(parts) != 2:
                continue
            running_name, running_id = parts
            for img in images:
                if (running_name == img or running_name.endswith('/' + img)
                        or running_name.endswith('/' + img + ':latest')):
                    old_ids[img] = running_id
        self._previous_image_ids[target.name] = {
            image_id for image_id in old_ids.values() if image_id}

        out.line('')
        out.info('[1/3] Pulling latest images...')
        pull_failed = run_stream(['podman-compose', 'pull'], out,
                                 cwd=target.path) != 0
        if pull_failed:
            out.warn('Failed to pull one or more images')

        out.line('')
        out.info('Checking for breaking changes...')
        verdict = RESULT_OK
        checks = []  # [(image, CheckResult)] for changed images
        for img in images:
            old_id = old_ids.get(img) or ''
            new_id = breaking.image_id(img)
            if not old_id or not new_id or old_id == new_id:
                continue  # new install or nothing changed
            result = breaking.check_image(img, old_id, new_id, target.name,
                                         self.cfg.repos, self.cfg.github_token)
            checks.append((img, result))
            self._report_check(img, result)
            if result.status == breaking.STATUS_BREAKING:
                verdict = RESULT_BLOCKED
            elif result.status == breaking.STATUS_UNKNOWN:
                if self.strict:
                    verdict = RESULT_BLOCKED
                elif verdict == RESULT_OK:
                    verdict = RESULT_WARN
        if not checks:
            out.ok('All images up to date')

        if verdict == RESULT_BLOCKED and not self.force:
            self._restore_tags(old_ids)
            if self.dry_run or self.check_only:
                out.warn(f"Dry run: breaking changes detected for '{target.name}'; "
                         'a real update would be blocked')
            else:
                out.error(f"Stack '{target.name}' will NOT be updated "
                          '(breaking changes)')
            self._notify_blocked(target, checks)
            return RESULT_BLOCKED

        if self.dry_run or self.check_only:
            self._restore_tags(old_ids)
            out.info('Dry run: nothing restarted, image tags restored')
            return RESULT_WARN if (verdict == RESULT_WARN or pull_failed) else RESULT_OK

        if verdict == RESULT_BLOCKED:
            out.warn('Force: updating despite breaking changes')

        out.line('')
        out.info('[2/3] Stopping containers...')
        if run(['podman-compose', 'down'], cwd=target.path).returncode != 0:
            out.warn('Failed to stop some containers')

        out.line('')
        out.info('[3/3] Starting containers...')
        if run_stream(['podman-compose', 'up', '-d'], out, cwd=target.path) != 0:
            out.error('Failed to start containers')
            self._notify_failure(target, 'podman-compose up -d failed')
            return RESULT_FAILED

        out.line('')
        out.info('Images:')
        for img in images:
            old_id = old_ids.get(img) or ''
            new_id = breaking.image_id(img)
            if not new_id:
                out.error(f'  {img} - not available')
            elif not old_id:
                out.ok(f'  {img} - downloaded')
            elif old_id != new_id:
                out.ok(f'  {img} - updated')
            else:
                out.dim(f'  {img} - up to date')

        post = health.wait_healthy(target, self.cfg.health_timeout, out=out)
        out.line('')
        self._report_health('after update', post, baseline=pre)
        return self._evaluate(target, pre, post,
                              had_warnings=pull_failed or verdict == RESULT_WARN)

    def _running_container_ids(self, target):
        r = run(['podman', 'ps', '-aq', '--filter',
                 f'label=com.docker.compose.project.working_dir={target.path}'])
        return r.stdout.split() if r.returncode == 0 else []

    def _restore_tags(self, old_ids):
        """Point tags back at the previously installed images, so a reboot or
        a manual 'up' does not start the new version anyway."""
        for img, old_id in old_ids.items():
            if old_id:
                run(['podman', 'tag', old_id, img])

    # ---------- quadlet containers ----------

    def _update_quadlet(self, target, pre):
        out = self.out
        if not target.images:
            out.error('No Image= found in unit file')
            return RESULT_FAILED
        image = target.images[0]
        container = target.containers[0] if target.containers else target.name

        # Old id: what the running container uses, else the local tag
        old_id = ''
        r = run(['podman', 'inspect', '--format', '{{.Image}}', container])
        if r.returncode == 0:
            old_id = r.stdout.strip()
        if not old_id:
            old_id = breaking.image_id(image)
        if old_id:
            self._previous_image_ids[target.name] = {old_id}

        out.line('')
        out.info('[1/3] Pulling latest image...')
        pull_failed = run_stream(['podman', 'pull', image], out) != 0
        if pull_failed:
            out.warn('Failed to pull the image')

        new_id = breaking.image_id(image)
        verdict = RESULT_OK
        check_result = None
        changed = bool(old_id and new_id and old_id != new_id)
        if changed:
            out.line('')
            out.info('Checking for breaking changes...')
            check_result = breaking.check_image(
                image, old_id, new_id, target.name,
                self.cfg.repos, self.cfg.github_token)
            self._report_check(image, check_result)
            if check_result.status == breaking.STATUS_BREAKING:
                verdict = RESULT_BLOCKED
            elif check_result.status == breaking.STATUS_UNKNOWN:
                verdict = RESULT_BLOCKED if self.strict else RESULT_WARN
        elif new_id:
            out.ok('Image up to date')

        if verdict == RESULT_BLOCKED and not self.force:
            if old_id:
                run(['podman', 'tag', old_id, image])
            if self.dry_run or self.check_only:
                out.warn(f"Dry run: breaking changes detected for '{target.name}'; "
                         'a real update would be blocked')
            else:
                out.error(f"Container '{target.name}' will NOT be updated "
                          '(breaking changes)')
            self._notify_blocked(target, [(image, check_result)])
            return RESULT_BLOCKED

        if self.dry_run or self.check_only:
            if changed and old_id:
                run(['podman', 'tag', old_id, image])
            out.info('Dry run: container not restarted, image tag restored')
            return RESULT_WARN if (verdict == RESULT_WARN or pull_failed) else RESULT_OK

        if not changed:
            out.ok('Nothing to do')
            return RESULT_WARN if pull_failed else RESULT_OK

        if verdict == RESULT_BLOCKED:
            out.warn('Force: updating despite breaking changes')

        out.line('')
        out.info('[2/3] Restarting service...')
        if run(['systemctl', 'restart', target.service]).returncode != 0:
            out.error(f'Failed to restart {target.service}')
            self._notify_failure(target, f'systemctl restart {target.service} failed')
            return RESULT_FAILED

        out.info('[3/3] Waiting for health...')
        post = health.wait_healthy(target, self.cfg.health_timeout, out=out)
        out.line('')
        self._report_health('after update', post, baseline=pre)
        return self._evaluate(target, pre, post,
                              had_warnings=pull_failed or verdict == RESULT_WARN)

    # ---------- targeted image cleanup ----------

    def _record_cleanup_candidates(self, target):
        """Remember superseded IDs only when all current IDs are known."""
        old_ids = self._previous_image_ids.get(target.name, set())
        if not old_ids:
            return
        new_ids = set()
        for image in target.images:
            image_id = breaking.image_id(image)
            if not image_id:
                self.out.warn(f'Skipping old-image cleanup for {target.name}: '
                              f'could not inspect current image {image}')
                return
            new_ids.add(image_id)
        self._cleanup_candidates.update(old_ids - new_ids)

    def _configured_image_ids(self):
        """Return current IDs for every app, or None when safety is unknown."""
        try:
            targets = discover_all(self.cfg)
        except OSError as e:
            self.out.warn(f'Skipping old-image cleanup: discovery failed: {e}')
            return None
        current_ids = set()
        for target in targets:
            if target.type == 'compose' and not load_compose_details(target):
                self.out.warn('Skipping old-image cleanup: could not read '
                              f'compose config for {target.name}')
                return None
            for image in target.images:
                image_id = breaking.image_id(image)
                if not image_id:
                    self.out.warn('Skipping old-image cleanup: could not '
                                  f'inspect {image} for {target.name}')
                    return None
                current_ids.add(image_id)
        return current_ids

    def _cleanup_old_images(self):
        """Remove only unreferenced, superseded images of updated apps."""
        candidates = sorted(self._cleanup_candidates)
        if not candidates:
            return
        self.out.line('')
        self.out.info('Cleaning up superseded images from updated apps...')
        current_ids = self._configured_image_ids()
        if current_ids is None:
            return
        for image_id in candidates:
            short_id = image_id[:12]
            if image_id in current_ids:
                self.out.dim(f'Keeping image {short_id}: still current for an app')
                continue
            r = run(['podman', 'ps', '-aq', '--filter',
                     f'ancestor={image_id}'])
            if r.returncode != 0:
                self.out.warn(f'Keeping image {short_id}: '
                              'could not check container usage')
                continue
            if r.stdout.split():
                self.out.dim(f'Keeping image {short_id}: still used by a container')
                continue
            self.out.info(f'Removing old image {short_id}...')
            r = run(['podman', 'image', 'rm', image_id])
            if r.returncode != 0:
                detail = (r.stderr or r.stdout).strip()
                suffix = f': {detail}' if detail else ''
                self.out.warn(f'Failed to remove image {short_id}{suffix}')
            else:
                self.out.ok(f'Removed old image {short_id}')

    # ---------- reporting, evaluation, notifications ----------

    def _report_check(self, image, result):
        for msg in result.messages:
            if result.status == breaking.STATUS_SAFE:
                self.out.ok(f'  {image}: {msg}')
            elif result.status == breaking.STATUS_BREAKING:
                self.out.error(f'  {image}: {msg}')
            elif result.status == breaking.STATUS_SKIPPED:
                self.out.dim(f'  {image}: {msg}')
            else:
                self.out.warn(f'  {image}: {msg}')

    def _report_health(self, label, snap, baseline):
        self.out.line('')
        self.out.info(f'Health check {label}:')
        if not snap:
            self.out.dim('  (no containers found)')
            return
        for name, state in snap.items():
            if state is None:
                self.out.error(f'  {name} - not found')
                continue
            status, h = state['status'], state['health']
            suffix = f' ({h})' if h not in ('', 'none') else ''
            if health.is_healthy(state):
                self.out.ok(f'  {name} - {status}{suffix}')
            else:
                mark = ''
                if baseline and not health.is_healthy(baseline.get(name)):
                    mark = ' (pre-existing)'
                self.out.warn(f'  {name} - {status}{suffix}{mark}')

    def _evaluate(self, target, pre, post, had_warnings):
        """Compare post-update health against the pre-update baseline."""
        new_failures, pre_existing = [], []
        for name, state in post.items():
            if health.is_healthy(state):
                continue
            if health.is_healthy(pre.get(name)):
                new_failures.append(name)
            else:
                pre_existing.append(name)
        if new_failures:
            self.out.error('Unhealthy after update: ' + ', '.join(new_failures))
            self._notify_failure(
                target, 'Health check failed after update',
                fields=[('Unhealthy containers', ', '.join(new_failures))])
            return RESULT_FAILED
        if pre_existing:
            self.out.warn('Still unhealthy (pre-existing): ' + ', '.join(pre_existing))
            return RESULT_WARN
        return RESULT_WARN if had_warnings else RESULT_OK

    def _send_discord(self, level, title, description, fields=None):
        webhook = self.cfg.discord_webhook
        if not webhook:
            self.out.dim('(no Discord webhook configured, skipping notification)')
            return
        if notify.send(webhook, title, description, level, fields):
            self.out.dim('Discord notification sent')
        else:
            self.out.warn('Failed to send Discord notification')

    def _notify_blocked(self, target, checks):
        fields = [(img, '\n'.join(r.messages))
                  for img, r in checks
                  if r is not None and r.status == breaking.STATUS_BREAKING]
        if self.dry_run or self.check_only:
            description = ('Dry run: breaking changes detected in release notes; '
                           'a real update would be blocked.')
        else:
            description = ('Breaking changes detected in release notes. '
                           'The update was NOT performed.')
        self._send_discord('error', f'Update blocked: {target.name}',
                           description, fields)

    def _notify_failure(self, target, reason, fields=None):
        self._send_discord('error', f'Update failed: {target.name}', reason, fields)

    def _send_success_summary(self, results):
        bad = [n for n, r in results.items()
               if r in (RESULT_BLOCKED, RESULT_FAILED)]
        if bad:
            return  # individual notifications were already sent
        if self.cfg.data.get('notify_success') and results:
            lines = [f'{name}: {result}' for name, result in results.items()]
            self._send_discord('ok', 'podman-mgmt update finished', '\n'.join(lines))
