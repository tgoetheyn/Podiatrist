"""Breaking-change detection via GitHub release notes.

Ported from update_compose.sh: versions are read from the
org.opencontainers.image.version image label; GitHub release notes between
the old and the new version are scanned for breaking-change keywords.
"""

import json
import re
import urllib.error
import urllib.request

from .util import run, version_of, newer

BREAKING_RE = re.compile(
    r'breaking|action required|manual (migration|intervention|steps? required)',
    re.IGNORECASE)
NO_BREAKING_RE = re.compile(r'(no|non[- ])[ -]*breaking', re.IGNORECASE)

STATUS_SAFE = 'safe'
STATUS_BREAKING = 'breaking'
STATUS_UNKNOWN = 'unknown'
STATUS_SKIPPED = 'skipped'


class CheckResult:
    def __init__(self, status, image, messages=None, hits=None):
        self.status = status  # safe | breaking | unknown | skipped
        self.image = image
        self.messages = messages or []
        self.hits = hits or []  # [(tag, url)] of flagged releases


def image_name_without_tag(image):
    """'ghcr.io/owner/app:1.2@sha256:...' -> 'ghcr.io/owner/app'."""
    name = image.split('@')[0]
    parts = name.split('/')
    if ':' in parts[-1]:
        parts[-1] = parts[-1].split(':')[0]
    return '/'.join(parts)


def resolve_repo(image, target_name, repos):
    """Resolve the GitHub repo for an image.

    Lookup order: config entry for the image name (without tag), config entry
    for the full image string, config entry for the target name.
    Returns (repo, source) where source is 'config', 'skip' or None.
    """
    name = image_name_without_tag(image)
    for key in (name, image, target_name):
        if key in repos:
            value = repos[key]
            if value == 'skip':
                return None, 'skip'
            return value, 'config'
    return None, None


def repo_from_label(source_url):
    """Extract 'owner/repo' from an org.opencontainers.image.source URL."""
    if not source_url:
        return None
    m = re.search(r'github\.com[/:]([^/]+/[^/#?]+)', source_url)
    if not m:
        return None
    repo = m.group(1)
    if repo.endswith('.git'):
        repo = repo[:-len('.git')]
    return repo


def normalize_repo(value):
    """Normalize a repository mapping to 'owner/repo', 'skip', or ''."""
    value = str(value or '').strip()
    if not value or value.lower() == 'auto':
        return ''
    if value.lower() == 'skip':
        return 'skip'
    repo = repo_from_label(value) or value
    if repo.endswith('.git'):
        repo = repo[:-len('.git')]
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo):
        raise ValueError(
            'repository must be owner/repo, a GitHub URL, skip, or empty')
    return repo


def image_labels(image_id):
    """Labels of an image (by id or name) as a dict."""
    r = run(['podman', 'image', 'inspect', '--format', '{{json .Config.Labels}}',
             image_id])
    if r.returncode != 0:
        return {}
    try:
        return json.loads(r.stdout) or {}
    except json.JSONDecodeError:
        return {}


def image_id(image):
    """Current local image id for a name, or '' when not present."""
    r = run(['podman', 'image', 'inspect', '--format', '{{.Id}}', image])
    return r.stdout.strip() if r.returncode == 0 else ''


def github_get(url, token):
    headers = {
        'Accept': 'application/vnd.github+json',
        'User-Agent': 'podman-mgmt',
    }
    if token:
        headers['Authorization'] = 'Bearer ' + token
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode())


def release_flagged(name, body):
    """True when release notes mention a breaking change.

    'no breaking changes' / 'non-breaking' are stripped before matching.
    """
    text = (name or '') + '\n' + (body or '')
    text = NO_BREAKING_RE.sub('', text)
    return bool(BREAKING_RE.search(text))


def check_image(image, old_id, new_id, target_name, repos, token):
    """Compare old and new image and scan the release notes in between.

    Returns a CheckResult with status:
      'safe'      no breaking changes found (includes same-version rebuilds)
      'breaking'  breaking changes found; result.hits lists the releases
      'unknown'   could not verify (no version labels, no repo, API failure,
                  incomplete release notes)
      'skipped'   checking disabled via config
    """
    repo, source = resolve_repo(image, target_name, repos)
    if source == 'skip':
        return CheckResult(STATUS_SKIPPED, image, ['check skipped (config)'])

    old_labels = image_labels(old_id)
    new_labels = image_labels(new_id)
    old = version_of(old_labels.get('org.opencontainers.image.version', ''))
    new = version_of(new_labels.get('org.opencontainers.image.version', ''))
    if not old or not new:
        return CheckResult(STATUS_UNKNOWN, image, [
            f'no version label on image (old={old or "?"}, new={new or "?"})'])
    if old == new:
        return CheckResult(STATUS_SAFE, image,
                           [f'rebuild of the same version ({new})'])
    if old.split('.')[0] != new.split('.')[0]:
        return CheckResult(STATUS_BREAKING, image,
                           [f'MAJOR version change {old} -> {new}'])
    if not newer(new, old):
        return CheckResult(STATUS_UNKNOWN, image, [f'downgrade {old} -> {new}'])

    if not repo:
        repo = repo_from_label(
            new_labels.get('org.opencontainers.image.source', ''))
    if not repo:
        return CheckResult(STATUS_UNKNOWN, image,
                           [f'no GitHub repository known ({old} -> {new})'])

    reached = False  # saw a release <= old version, so notes are complete
    found = False    # saw at least one release in the (old, new] range
    hits = []
    try:
        for page in range(1, 6):
            data = github_get(
                f'https://api.github.com/repos/{repo}/releases'
                f'?per_page=100&page={page}', token)
            if not isinstance(data, list) or not data:
                break
            for rel in data:
                if rel.get('draft') or rel.get('prerelease'):
                    continue
                tag = rel.get('tag_name', '')
                ver = version_of(tag)
                if not ver:
                    continue
                if not newer(ver, old):
                    reached = True
                    continue
                if newer(ver, new):
                    continue
                found = True
                if release_flagged(rel.get('name'), rel.get('body')):
                    hits.append((tag, rel.get('html_url', '')))
            if reached:
                break
    except urllib.error.HTTPError as e:
        return CheckResult(STATUS_UNKNOWN, image,
                           [f'GitHub API error {e.code} for {repo}'])
    except (urllib.error.URLError, ValueError, OSError) as e:
        return CheckResult(STATUS_UNKNOWN, image,
                           [f'GitHub request failed for {repo}: {e}'])

    if hits:
        msgs = [f'possible breaking change in {tag} ({url})' for tag, url in hits]
        return CheckResult(STATUS_BREAKING, image, msgs, hits)
    if not found or not reached:
        return CheckResult(STATUS_UNKNOWN, image,
                           [f'release notes {old} -> {new} incomplete in {repo}'])
    return CheckResult(STATUS_SAFE, image,
                       [f'no breaking changes found ({old} -> {new}, repo {repo})'])
