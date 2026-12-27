/* Podiatrist web GUI — SPA logic */

(function () {
  'use strict';

  // ---------- State ----------
  var state = {
    authenticated: false,
    hasUsers: false,
    targets: [],
    schedules: [],
    jobs: [],
    jobDetails: {},
    config: null,
    updateRunning: false,
    eventSource: null,
    currentView: 'targets',
    targetSearch: '',
    expandedTarget: null,
    expandedSchedules: {},
    expandedJobs: {},
  };

  // ---------- Helpers ----------

  function $(id) { return document.getElementById(id); }

  function el(tag, className, text) {
    var e = document.createElement(tag);
    if (className) e.className = className;
    if (text !== undefined) e.textContent = text;
    return e;
  }

  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function toast(message, type) {
    var container = $('toast-container');
    var t = el('div', 'toast' + (type ? ' ' + type : ''), message);
    container.appendChild(t);
    setTimeout(function () {
      t.style.opacity = '0';
      t.style.transition = 'opacity 0.3s';
      setTimeout(function () { t.remove(); }, 300);
    }, 4000);
  }

  function api(path, options) {
    options = options || {};
    options.headers = options.headers || {};
    if (options.body && typeof options.body !== 'string') {
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify(options.body);
    }
    return fetch(path, options).then(function (resp) {
      if (resp.status === 401 && path !== '/api/login' && path !== '/api/auth/status') {
        showAuthView();
        throw new Error('Session expired');
      }
      return resp.json().then(function (data) {
        if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
        return data;
      });
    });
  }

  // ---------- Auth ----------

  function showAuthView() {
    state.authenticated = false;
    $('view-main').classList.add('hidden');
    $('view-auth').classList.remove('hidden');
    if (state.eventSource) { state.eventSource.close(); state.eventSource = null; }
    api('/api/auth/status').then(function (data) {
      state.hasUsers = data.has_users;
      if (!data.has_users) {
        $('auth-subtitle').textContent = 'Create your admin account';
        $('auth-submit').textContent = 'Create Account';
      } else {
        $('auth-subtitle').textContent = 'Sign in to continue';
        $('auth-submit').textContent = 'Sign In';
      }
    }).catch(function () {});
  }

  function showMainView() {
    state.authenticated = true;
    $('view-auth').classList.add('hidden');
    $('view-main').classList.remove('hidden');
    connectEvents();
    navigate(state.currentView);
    checkUpdateStatus();
  }

  function handleAuthSubmit(e) {
    e.preventDefault();
    var username = $('auth-username').value.trim();
    var password = $('auth-password').value;
    var errorBox = $('auth-error');
    errorBox.classList.add('hidden');

    var endpoint = state.hasUsers ? '/api/login' : '/api/setup';
    api(endpoint, {
      method: 'POST',
      body: { username: username, password: password },
    }).then(function () {
      $('form-auth').reset();
      showMainView();
    }).catch(function (err) {
      errorBox.textContent = err.message;
      errorBox.classList.remove('hidden');
    });
  }

  function handleLogout() {
    api('/api/logout', { method: 'POST' }).catch(function () {}).then(function () {
      showAuthView();
    });
  }

  // ---------- SSE ----------

  function connectEvents() {
    if (state.eventSource) return;
    var es = new EventSource('/api/events');
    es.addEventListener('log', function (e) {
      var data = JSON.parse(e.data);
      appendOutputLine(data.line, data.styles);
    });
    es.addEventListener('done', function (e) {
      var data = JSON.parse(e.data);
      state.updateRunning = false;
      updateStatusBadge(data.ok ? 'ok' : 'failed',
                        data.ok ? 'Completed' : 'Finished with errors');
      refreshAll();
      if (state.currentView === 'jobs') loadJobs(true);
      checkUpdateStatus();
    });
    es.onerror = function () {
      // EventSource auto-reconnects; just reflect state
    };
    state.eventSource = es;
  }

  function makeLogLine(line, styles) {
    var div = el('div');
    div.textContent = line || ' ';
    if (styles && styles.length) {
      styles.forEach(function (s) {
        if (s === 'green') div.classList.add('line-ok');
        else if (s === 'yellow') div.classList.add('line-warn');
        else if (s === 'red') div.classList.add('line-error');
        else if (s === 'bold') div.classList.add('line-bold');
        else if (s === 'dim') div.classList.add('line-dim');
        else if (s === 'cyan') div.classList.add('line-cyan');
      });
    }
    return div;
  }

  function appendOutputLine(line, styles) {
    var output = $('update-output');
    var card = $('update-output-card');
    card.style.display = '';
    output.appendChild(makeLogLine(line, styles));
    output.scrollTop = output.scrollHeight;
  }

  function updateStatusBadge(cls, text) {
    var badge = $('update-status-badge');
    badge.className = 'badge ' + cls;
    badge.textContent = text;
  }

  // ---------- Navigation ----------

  function navigate(view) {
    state.currentView = view;
    document.querySelectorAll('.nav-link').forEach(function (link) {
      link.classList.toggle('active', link.dataset.view === view);
    });
    document.querySelectorAll('.page').forEach(function (page) {
      page.classList.add('hidden');
    });
    $('page-' + view).classList.remove('hidden');
    if (view === 'targets' || view === 'schedules') refreshAll();
    if (view === 'jobs') loadJobs();
    if (view === 'settings') loadConfig();
  }

  // ---------- Data fetching ----------

  function fetchTargets() {
    return api('/api/targets').then(function (data) {
      state.targets = data.targets;
    });
  }

  function fetchSchedules() {
    return api('/api/schedules').then(function (data) {
      state.schedules = data.schedules;
    });
  }

  function refreshAll() {
    return Promise.all([fetchTargets(), fetchSchedules()]).then(function () {
      renderTargets();
      renderSchedules();
      renderScheduleFormTargets();
    }).catch(function (err) {
      toast('Failed to load data: ' + err.message, 'error');
    });
  }

  // ---------- Targets (merged dashboard + updates) ----------

  function renderTargets() {
    var list = $('targets-list');
    var query = state.targetSearch.trim().toLowerCase();
    var visible = state.targets.filter(function (t) {
      if (!query) return true;
      var haystack = [
        t.name,
        t.type,
        t.target_repo || '',
        (t.images || []).join(' '),
        (t.repos || []).map(function (r) { return r.repo || ''; }).join(' '),
      ].join(' ').toLowerCase();
      return haystack.indexOf(query) !== -1;
    });

    list.innerHTML = '';
    updateSelectedCount();
    if (!state.targets.length) {
      var empty = el('div', 'empty-state');
      empty.appendChild(el('p', '',
        'No Podman apps found. Check that compose_dir and quadlet_dir are configured correctly.'));
      list.appendChild(empty);
      return;
    }
    if (!visible.length) {
      var noMatches = el('div', 'empty-state');
      noMatches.appendChild(el('p', '', 'No Podman apps match your search.'));
      list.appendChild(noMatches);
      return;
    }
    visible.forEach(function (t) {
      list.appendChild(buildTargetRow(t));
    });
  }

  function targetRepoStatus(t) {
    var images = t.repos || [];
    var mapped = images.filter(function (r) { return !!r.repo; });
    var skipped = images.filter(function (r) { return r.source === 'skip'; });

    if (!images.length) {
      if (t.target_repo === 'skip') {
        return { label: 'Checks skipped', className: 'skipped',
          title: 'Breaking-change checks are disabled for this app.' };
      }
      if (t.target_repo) {
        return { label: 'Repo mapped', className: 'mapped',
          title: 'GitHub repository: ' + t.target_repo };
      }
    } else if (mapped.length === images.length) {
      var names = mapped.map(function (r) { return r.repo; })
        .filter(function (repo, index, all) { return all.indexOf(repo) === index; });
      return { label: 'Repo mapped', className: 'mapped',
        title: 'GitHub repository: ' + names.join(', ') };
    } else if (skipped.length === images.length) {
      return { label: 'Checks skipped', className: 'skipped',
        title: 'Breaking-change checks are disabled for all images of this app.' };
    } else if (mapped.length || skipped.length) {
      return { label: 'Partial repo mapping', className: 'partial',
        title: mapped.length + ' of ' + images.length +
          ' images have a repository mapping; ' + skipped.length +
          ' have checks skipped.' };
    }

    return { label: 'No repo mapping', className: 'missing',
      title: 'No explicit app or image repository mapping. Expand the app to add one; automatic image-label detection may still apply.' };
  }

  function buildTargetRow(t) {
    var row = el('div', 'target-row');
    var targetKey = t.type + ':' + t.name;
    row.dataset.name = t.name;

    var main = el('div', 'target-row-main');

    var cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.className = 'target-select';
    cb.value = t.name;
    cb.title = 'Select for batch update';
    cb.addEventListener('change', updateSelectedCount);
    cb.addEventListener('click', function (e) { e.stopPropagation(); });
    main.appendChild(cb);

    main.appendChild(el('span', 'target-name', t.name));
    main.appendChild(el('span', 'target-type ' + t.type, t.type));

    var repoStatus = targetRepoStatus(t);
    var repoBadge = el('span',
      'target-repo-status ' + repoStatus.className, repoStatus.label);
    repoBadge.title = repoStatus.title;
    main.appendChild(repoBadge);

    var imgCount = (t.images || []).length;
    main.appendChild(el('span', 'target-meta',
      imgCount + (imgCount === 1 ? ' image' : ' images')));

    var btn = el('button', 'btn btn-secondary btn-sm target-update-btn', 'Update');
    btn.addEventListener('click', function (e) {
      e.stopPropagation();
      runUpdate([t.name], false);
    });
    main.appendChild(btn);

    var chevron = el('span', 'target-chevron', '\u25B8');
    main.appendChild(chevron);

    var details = el('div', 'target-details hidden');
    buildTargetDetails(details, t);

    if (state.expandedTarget === targetKey) {
      details.classList.remove('hidden');
      chevron.classList.add('expanded');
      row.classList.add('expanded');
    }

    main.addEventListener('click', function () {
      var opening = details.classList.contains('hidden');
      if (opening) {
        document.querySelectorAll('#targets-list .target-row.expanded')
          .forEach(function (openRow) {
            if (openRow === row) return;
            openRow.classList.remove('expanded');
            openRow.querySelector('.target-details').classList.add('hidden');
            openRow.querySelector('.target-chevron').classList.remove('expanded');
          });
      }
      details.classList.toggle('hidden', !opening);
      chevron.classList.toggle('expanded', opening);
      row.classList.toggle('expanded', opening);
      state.expandedTarget = opening ? targetKey : null;
    });

    row.appendChild(main);
    row.appendChild(details);
    return row;
  }

  function buildTargetDetails(container, t) {
    var grid = el('div', 'target-detail-grid');

    function addItem(label, value) {
      var item = el('div', 'target-detail-item');
      item.appendChild(el('span', 'detail-label', label));
      item.appendChild(el('span', 'detail-value', value));
      grid.appendChild(item);
    }

    addItem('Path', t.path);
    if (t.type === 'quadlet' && t.service) addItem('Service', t.service);
    container.appendChild(grid);
    container.appendChild(buildTargetRepoMapping(t));

    if (t.images && t.images.length) {
      container.appendChild(el('div', 'detail-label', 'Images'));
      var images = el('div', 'target-images');
      t.images.forEach(function (img, i) {
        var line = el('div', 'target-image');
        line.appendChild(el('span', '', img));
        var repoInfo = (t.repos || [])[i];
        if (repoInfo) {
          var note = repoInfo.source === 'skip' ? 'check skipped'
            : (repoInfo.repo || 'auto-detect');
          line.appendChild(el('span', 'repo-note', '[' + note + ']'));
        }
        images.appendChild(line);
      });
      container.appendChild(images);
    }

    if (t.containers && t.containers.length) {
      container.appendChild(el('div', 'detail-label', 'Containers'));
      var containers = el('div', 'target-images');
      t.containers.forEach(function (c) {
        containers.appendChild(el('div', 'target-image', c));
      });
      container.appendChild(containers);
    }
  }

  function buildTargetRepoMapping(t) {
    var section = el('div', 'target-repo-mapping');
    section.appendChild(el('div', 'detail-label', 'Repository Mapping'));

    var row = el('div', 'target-repo-form');
    var input = document.createElement('input');
    input.type = 'text';
    input.className = 'target-repo-input';
    input.value = t.target_repo || '';
    input.placeholder = 'owner/repo or GitHub URL';
    input.setAttribute('aria-label', 'Git repository for ' + t.name);

    var fetchBtn = el('button', 'btn btn-secondary btn-sm', 'Fetch gitrepo');
    var saveBtn = el('button', 'btn btn-primary btn-sm', 'Save Mapping');
    fetchBtn.type = 'button';
    saveBtn.type = 'button';
    row.appendChild(input);
    row.appendChild(fetchBtn);
    row.appendChild(saveBtn);
    section.appendChild(row);
    section.appendChild(el('small', 'form-hint',
      'App default for changelog checks. GitHub repositories are verified before saving. Leave empty and save for automatic detection, or use skip. Image-specific mappings configured with the CLI take precedence.'));

    fetchBtn.addEventListener('click', function () {
      fetchTargetRepo(t, input, fetchBtn);
    });
    saveBtn.addEventListener('click', function () {
      saveTargetRepo(t, input, saveBtn);
    });
    input.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') {
        e.preventDefault();
        saveTargetRepo(t, input, saveBtn);
      }
    });
    return section;
  }

  function targetRepoPath(t, action) {
    return '/api/targets/' + encodeURIComponent(t.name) + '/' + action;
  }

  function fetchTargetRepo(t, input, button) {
    button.disabled = true;
    api(targetRepoPath(t, 'fetch-repo'), {
      method: 'POST',
      body: { type: t.type },
    }).then(function (data) {
      input.value = data.repo;
      input.focus();
      toast('Found ' + data.repo + ' from ' + data.image +
        '. Review it and click Save Mapping.', 'success');
    }).catch(function (err) {
      toast('Could not fetch gitrepo: ' + err.message, 'error');
    }).then(function () {
      button.disabled = false;
    });
  }

  function saveTargetRepo(t, input, button) {
    button.disabled = true;
    button.textContent = 'Verifying...';
    api(targetRepoPath(t, 'repo'), {
      method: 'POST',
      body: { type: t.type, repo: input.value.trim() },
    }).then(function (data) {
      toast(data.repo ? 'Repository mapping saved for ' + t.name
        : 'Repository mapping cleared for ' + t.name, 'success');
      fetchTargets().then(renderTargets).catch(function (err) {
        toast('Mapping saved, but the app list could not be refreshed: ' +
          err.message, 'error');
      });
    }).catch(function (err) {
      toast('Failed to save repository: ' + err.message, 'error');
    }).then(function () {
      button.disabled = false;
      button.textContent = 'Save Mapping';
    });
  }

  function getSelectedTargets() {
    var selected = [];
    document.querySelectorAll('#targets-list .target-select:checked')
      .forEach(function (cb) { selected.push(cb.value); });
    return selected;
  }

  function updateSelectedCount() {
    $('selected-count').textContent = getSelectedTargets().length;
  }

  function checkUpdateStatus() {
    api('/api/status').then(function (data) {
      state.updateRunning = data.update_running;
      var banner = $('targets-status');
      var btnAll = $('btn-update-all');
      var btnSel = $('btn-update-selected');
      if (data.update_running) {
        banner.className = 'status-banner running';
        banner.innerHTML = '<span class="loading-spinner" style="width:16px;height:16px;border-width:2px;margin:0"></span> An update is currently running...';
        banner.classList.remove('hidden');
        btnAll.disabled = true;
        btnSel.disabled = true;
        $('update-output-card').style.display = '';
        updateStatusBadge('running', 'Running...');
      } else {
        banner.classList.add('hidden');
        btnAll.disabled = false;
        btnSel.disabled = false;
      }
    }).catch(function () {});
  }

  function runUpdate(targets, wantAll) {
    if (state.updateRunning) {
      toast('An update is already running', 'error');
      return;
    }
    var body = {
      targets: targets,
      all: wantAll,
      dry_run: $('opt-dry-run').checked,
      force: $('opt-force').checked,
      strict: $('opt-strict').checked,
      no_prune: $('opt-no-prune').checked,
    };

    $('update-output').innerHTML = '';
    $('update-output-card').style.display = '';
    updateStatusBadge('running', 'Starting...');

    api('/api/update', { method: 'POST', body: body }).then(function (data) {
      toast('Update started (run ' + data.run_id + ')');
      state.updateRunning = true;
      updateStatusBadge('running', 'Running...');
      checkUpdateStatus();
    }).catch(function (err) {
      toast('Failed to start update: ' + err.message, 'error');
      updateStatusBadge('failed', 'Failed to start');
    });
  }

  // ---------- Job history ----------

  function loadJobs(quiet) {
    return api('/api/jobs').then(function (data) {
      state.jobs = data.jobs;
      renderJobs();
      Object.keys(state.expandedJobs).forEach(function (id) {
        if (state.expandedJobs[id]) loadJobDetails(id, true);
      });
    }).catch(function (err) {
      if (!quiet) toast('Failed to load jobs: ' + err.message, 'error');
    });
  }

  function loadJobDetails(id, quiet) {
    return api('/api/jobs/' + encodeURIComponent(id)).then(function (data) {
      state.jobDetails[id] = data.job;
      var container = $('job-details-' + id);
      if (container) renderJobDetails(container, data.job);
    }).catch(function (err) {
      if (!quiet) toast('Failed to load job logs: ' + err.message, 'error');
    });
  }

  function renderJobs() {
    var list = $('jobs-list');
    list.innerHTML = '';
    if (!state.jobs.length) {
      var empty = el('div', 'empty-state');
      empty.innerHTML = '<div class="empty-icon">J</div><p>No jobs recorded in the last 30 days.</p>';
      list.appendChild(empty);
      return;
    }
    state.jobs.forEach(function (job) {
      list.appendChild(buildJobRow(job));
    });
  }

  function buildJobRow(job) {
    var row = el('div', 'target-row job-row');
    row.dataset.id = job.id;

    var main = el('div', 'target-row-main job-row-main');
    main.appendChild(el('span', 'badge ' + job.status, job.status));
    main.appendChild(el('span', 'target-name', jobSource(job)));
    main.appendChild(el('span', 'target-meta', formatTimestamp(job.started_at)));
    main.appendChild(el('span', 'job-target-count',
      job.targets.length + (job.targets.length === 1 ? ' target' : ' targets')));
    main.appendChild(el('span', 'job-duration', formatDuration(job)));

    var chevron = el('span', 'target-chevron', '\u25B8');
    main.appendChild(chevron);

    var details = el('div', 'target-details job-details hidden');
    details.id = 'job-details-' + job.id;

    if (state.expandedJobs[job.id]) {
      details.classList.remove('hidden');
      chevron.classList.add('expanded');
      row.classList.add('expanded');
      renderJobDetails(details, state.jobDetails[job.id] || job);
    }

    main.addEventListener('click', function () {
      var nowHidden = details.classList.toggle('hidden');
      chevron.classList.toggle('expanded', !nowHidden);
      row.classList.toggle('expanded', !nowHidden);
      state.expandedJobs[job.id] = !nowHidden;
      if (!nowHidden) {
        renderJobDetails(details, state.jobDetails[job.id] || job);
        loadJobDetails(job.id);
      }
    });

    row.appendChild(main);
    row.appendChild(details);
    return row;
  }

  function renderJobDetails(container, job) {
    container.innerHTML = '';

    var options = ['run: ' + job.run_id];
    if (job.dry_run) options.push('dry-run');
    if (job.force) options.push('force');
    if (job.strict) options.push('strict');
    if (!job.prune) options.push('no-prune');
    container.appendChild(el('div', 'job-options', options.join(' | ')));

    if (job.targets && job.targets.length) {
      container.appendChild(el('div', 'detail-label', 'Target outcomes'));
      var targets = el('div', 'job-targets');
      job.targets.forEach(function (target) {
        var item = el('span', 'job-target');
        item.appendChild(el('span', '', target.name));
        item.appendChild(el('span', 'badge ' + target.status, target.status));
        targets.appendChild(item);
      });
      container.appendChild(targets);
    }

    if (job.error) {
      var error = el('div', 'form-error', job.error);
      container.appendChild(error);
    }

    container.appendChild(el('div', 'detail-label',
      'Logs (' + (job.log_count || 0) + ')'));
    var output = el('pre', 'terminal-output job-log');
    if (Array.isArray(job.logs)) {
      if (!job.logs.length) {
        output.appendChild(el('div', 'line-dim', 'No log lines captured.'));
      }
      job.logs.forEach(function (log) {
        var line = makeLogLine(log.line, log.styles);
        if (log.target_name) line.title = 'Target: ' + log.target_name;
        output.appendChild(line);
      });
    } else {
      output.appendChild(el('div', 'line-dim', 'Loading logs...'));
    }
    container.appendChild(output);
  }

  function jobSource(job) {
    var source = job.source === 'schedule' ? 'scheduler' : job.source;
    return job.schedule_name ? source + ' / ' + job.schedule_name : source;
  }

  function formatTimestamp(timestamp) {
    if (!timestamp) return '-';
    return new Date(timestamp * 1000).toLocaleString('en-GB', {
      timeZone: 'Europe/Brussels',
      day: '2-digit', month: 'short', year: 'numeric',
      hour: '2-digit', minute: '2-digit', second: '2-digit',
    });
  }

  function formatDuration(job) {
    if (job.status === 'running' || job.finished_at === null) return 'running';
    var seconds = Math.max(0, Math.round(job.duration_seconds || 0));
    if (seconds < 60) return seconds + 's';
    var minutes = Math.floor(seconds / 60);
    var hours = Math.floor(minutes / 60);
    if (hours) return hours + 'h ' + (minutes % 60) + 'm';
    return minutes + 'm ' + (seconds % 60) + 's';
  }

  // ---------- Schedules ----------

  function renderSchedules() {
    var list = $('schedules-list');
    list.innerHTML = '';
    if (!state.schedules.length) {
      var empty = el('div', 'empty-state');
      empty.innerHTML = '<div class="empty-icon">&#9200;</div><p>No schedules configured.<br>Create one to automate updates.</p>';
      list.appendChild(empty);
      return;
    }
    state.schedules.forEach(function (s) {
      list.appendChild(buildScheduleCard(s));
    });
  }

  function buildScheduleCard(s) {
    var card = el('div', 'schedule-card');
    card.dataset.name = s.name;

    var main = el('div', 'schedule-row-main');

    var info = el('div', 'schedule-info');
    var nameRow = el('div', 'schedule-name');
    nameRow.appendChild(el('span', '', s.name));
    var isActive = s.timer_active === 'active';
    nameRow.appendChild(el('span', 'badge ' + (isActive ? 'active' : 'inactive'),
                           isActive ? 'active' : 'inactive'));
    info.appendChild(nameRow);

    var details = el('div', 'schedule-details');
    var when = s.calendar ? ('calendar: ' + s.calendar) : ('every ' + s.interval);
    details.innerHTML =
      '<span>' + escapeHtml(when) + '</span>' +
      '<span>targets: ' + escapeHtml((s.targets || ['*']).join(', ')) + '</span>' +
      (s.dry_run ? '<span>dry-run</span>' : '') +
      (s.force ? '<span>force</span>' : '') +
      (s.strict ? '<span>strict</span>' : '');
    info.appendChild(details);
    main.appendChild(info);

    var actions = el('div', 'schedule-actions');

    var btnRun = el('button', 'btn btn-secondary btn-sm', 'Run Now');
    btnRun.addEventListener('click', function (e) {
      e.stopPropagation();
      scheduleAction(s.name, 'run');
    });
    actions.appendChild(btnRun);

    var btnToggle = el('button', 'btn btn-secondary btn-sm',
                       isActive ? 'Disable' : 'Enable');
    btnToggle.addEventListener('click', function (e) {
      e.stopPropagation();
      scheduleAction(s.name, isActive ? 'disable' : 'enable');
    });
    actions.appendChild(btnToggle);

    var btnDelete = el('button', 'btn btn-danger btn-sm', 'Delete');
    btnDelete.addEventListener('click', function (e) {
      e.stopPropagation();
      if (confirm('Delete schedule "' + s.name + '"?')) scheduleDelete(s.name);
    });
    actions.appendChild(btnDelete);

    var chevron = el('span', 'target-chevron', '\u25B8');
    actions.appendChild(chevron);
    main.appendChild(actions);

    var panel = el('div', 'schedule-details-panel hidden');
    buildSchedulePanel(panel, s);

    if (state.expandedSchedules[s.name]) {
      panel.classList.remove('hidden');
      chevron.classList.add('expanded');
      card.classList.add('expanded');
    }

    main.addEventListener('click', function () {
      var nowHidden = panel.classList.toggle('hidden');
      chevron.classList.toggle('expanded', !nowHidden);
      card.classList.toggle('expanded', !nowHidden);
      state.expandedSchedules[s.name] = !nowHidden;
    });

    card.appendChild(main);
    card.appendChild(panel);
    return card;
  }

  function scheduleTypeBoxes(container, type) {
    return Array.from(container.querySelectorAll('input[data-type="' + type + '"]'));
  }

  function updateScheduleGroup(groupCb, container) {
    var boxes = scheduleTypeBoxes(container, groupCb.dataset.type);
    if (!boxes.length) {
      groupCb.checked = false;
      groupCb.indeterminate = false;
      return;
    }
    var checked = boxes.filter(function (cb) { return cb.checked; }).length;
    groupCb.checked = checked === boxes.length;
    groupCb.indeterminate = checked > 0 && checked < boxes.length;
  }

  function toggleScheduleGroup(groupCb, container) {
    var checked = groupCb.checked;
    groupCb.indeterminate = false;
    scheduleTypeBoxes(container, groupCb.dataset.type).forEach(function (cb) {
      cb.checked = checked;
      cb.dispatchEvent(new Event('change'));
    });
    updateScheduleGroup(groupCb, container);
  }

  function appendScheduleGroupTargets(targets, container, groupCb) {
    if (groupCb.checked && !groupCb.indeterminate) {
      targets.push(groupCb.value);
      return;
    }
    scheduleTypeBoxes(container, groupCb.dataset.type).forEach(function (cb) {
      if (cb.checked) targets.push(cb.value);
    });
  }

  function buildSchedulePanel(panel, s) {
    panel.innerHTML = '';
    var current = s.targets || ['*'];
    var allSelected = current.indexOf('*') !== -1;

    var editFields = el('div', 'form-row form-row-inline sched-edit-fields');
    var nameGroup = el('div', 'form-group');
    nameGroup.appendChild(el('label', '', 'Name'));
    var nameInput = document.createElement('input');
    nameInput.type = 'text';
    nameInput.className = 'sched-edit-name';
    nameInput.value = s.name;
    nameInput.required = true;
    nameInput.title = 'Rename the schedule and its systemd service and timer units.';
    nameInput.setAttribute('aria-label', 'Schedule name');
    nameGroup.appendChild(nameInput);
    editFields.appendChild(nameGroup);

    if (s.calendar) {
      var calendarGroup = el('div', 'form-group');
      calendarGroup.appendChild(el('label', '', 'Calendar spec'));
      var calendarInput = document.createElement('input');
      calendarInput.type = 'text';
      calendarInput.className = 'sched-edit-calendar';
      calendarInput.value = s.calendar;
      calendarInput.required = true;
      calendarInput.placeholder = 'Sun 04:00';
      calendarInput.title = 'Systemd calendar expression, for example "Sun 04:00" or "daily".';
      calendarInput.setAttribute('aria-label', 'Calendar spec');
      calendarGroup.appendChild(calendarInput);
      editFields.appendChild(calendarGroup);
    }
    panel.appendChild(editFields);

    panel.appendChild(el('div', 'detail-label', 'Targets'));

    var groupOptions = el('div', 'sched-group-options');
    var allLabel = el('label', 'checkbox-label sched-all-label');
    allLabel.title = 'Run this schedule for every discovered Podman app.';
    var allCb = document.createElement('input');
    allCb.type = 'checkbox';
    allCb.className = 'sched-all-cb';
    allCb.checked = allSelected;
    allLabel.appendChild(allCb);
    allLabel.appendChild(el('span', '', 'All'));
    groupOptions.appendChild(allLabel);

    var composeLabel = el('label', 'checkbox-label');
    composeLabel.title = 'Run this schedule for every Compose app.';
    var composeCb = document.createElement('input');
    composeCb.type = 'checkbox';
    composeCb.className = 'sched-group-compose';
    composeCb.value = 'compose:*';
    composeCb.dataset.type = 'compose';
    composeCb.checked = current.indexOf('compose:*') !== -1;
    composeCb.disabled = allSelected;
    composeLabel.appendChild(composeCb);
    composeLabel.appendChild(el('span', '', 'Compose'));
    groupOptions.appendChild(composeLabel);

    var quadletLabel = el('label', 'checkbox-label');
    quadletLabel.title = 'Run this schedule for every Quadlet app.';
    var quadletCb = document.createElement('input');
    quadletCb.type = 'checkbox';
    quadletCb.className = 'sched-group-quadlet';
    quadletCb.value = 'quadlet:*';
    quadletCb.dataset.type = 'quadlet';
    quadletCb.checked = current.indexOf('quadlet:*') !== -1;
    quadletCb.disabled = allSelected;
    quadletLabel.appendChild(quadletCb);
    quadletLabel.appendChild(el('span', '', 'Quadlet'));
    groupOptions.appendChild(quadletLabel);
    panel.appendChild(groupOptions);

    var targetList = el('div', 'sched-target-list');
    state.targets.forEach(function (t) {
      var label = el('label', 'checkbox-label');
      var cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.value = t.name;
      cb.dataset.type = t.type;
      cb.checked = !allSelected && (current.indexOf(t.name) !== -1 ||
        current.indexOf(t.type + ':*') !== -1);
      cb.disabled = allSelected;
      label.appendChild(cb);
      label.appendChild(el('span', '', t.name));
      var groupCb = t.type === 'compose' ? composeCb : quadletCb;
      cb.addEventListener('change', function () {
        updateScheduleGroup(groupCb, targetList);
      });
      targetList.appendChild(label);
    });
    if (allSelected) targetList.classList.add('disabled');
    panel.appendChild(targetList);

    composeCb.addEventListener('change', function () {
      toggleScheduleGroup(composeCb, targetList);
    });
    quadletCb.addEventListener('change', function () {
      toggleScheduleGroup(quadletCb, targetList);
    });
    updateScheduleGroup(composeCb, targetList);
    updateScheduleGroup(quadletCb, targetList);

    allCb.addEventListener('change', function () {
      targetList.querySelectorAll('input').forEach(function (cb) {
        cb.disabled = allCb.checked;
      });
      [composeCb, quadletCb].forEach(function (cb) {
        cb.disabled = allCb.checked;
      });
      targetList.classList.toggle('disabled', allCb.checked);
    });

    panel.appendChild(el('div', 'detail-label', 'Options'));
    var opts = el('div', 'form-row-inline');
    var optionHelp = {
      dry_run: 'Pull images and check for breaking changes without restarting containers. Image tags are restored afterwards.',
      force: 'Update even when breaking changes are detected.',
      strict: 'Also block the update when the breaking-change check is inconclusive.',
      prune: 'After a successful update, remove only superseded images of updated apps. Images still used by any app or container are kept.',
    };
    [['dry_run', 'Dry run'], ['force', 'Force'], ['strict', 'Strict'],
     ['prune', 'Remove old images']]
      .forEach(function (pair) {
        var label = el('label', 'checkbox-label');
        label.title = optionHelp[pair[0]];
        var cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.className = 'sched-opt-' + pair[0];
        cb.checked = pair[0] === 'prune' ? s.prune !== false : !!s[pair[0]];
        label.appendChild(cb);
        label.appendChild(el('span', '', pair[1]));
        opts.appendChild(label);
      });
    panel.appendChild(opts);

    var actions = el('div', 'form-actions');
    actions.style.justifyContent = 'flex-start';
    var btnSave = el('button', 'btn btn-primary btn-sm sched-save', 'Save Changes');
    btnSave.addEventListener('click', function () {
      saveSchedule(s.name, panel);
    });
    actions.appendChild(btnSave);
    panel.appendChild(actions);
  }

  function saveSchedule(name, panel) {
    var targets;
    if (panel.querySelector('.sched-all-cb').checked) {
      targets = ['*'];
    } else {
      targets = [];
      appendScheduleGroupTargets(targets, panel,
        panel.querySelector('.sched-group-compose'));
      appendScheduleGroupTargets(targets, panel,
        panel.querySelector('.sched-group-quadlet'));
      if (!targets.length) {
        toast('Select at least one app group or target, or "All"', 'error');
        return;
      }
    }
    var newName = panel.querySelector('.sched-edit-name').value.trim();
    if (!newName) {
      toast('Schedule name cannot be empty', 'error');
      return;
    }
    var body = {
      name: newName,
      targets: targets,
      dry_run: panel.querySelector('.sched-opt-dry_run').checked,
      force: panel.querySelector('.sched-opt-force').checked,
      strict: panel.querySelector('.sched-opt-strict').checked,
      prune: panel.querySelector('.sched-opt-prune').checked,
    };
    var calendarInput = panel.querySelector('.sched-edit-calendar');
    if (calendarInput) {
      var calendar = calendarInput.value.trim();
      if (!calendar) {
        toast('Calendar spec cannot be empty', 'error');
        return;
      }
      body.calendar = calendar;
    }

    var saveBtn = panel.querySelector('.sched-save');
    saveBtn.disabled = true;
    api('/api/schedules/' + encodeURIComponent(name),
        { method: 'POST', body: body })
      .then(function (data) {
        var updatedName = data.name || newName;
        delete state.expandedSchedules[name];
        state.expandedSchedules[updatedName] = true;
        toast('Schedule "' + updatedName + '" updated', 'success');
        fetchSchedules().then(renderSchedules);
      })
      .catch(function (err) {
        toast('Failed to update schedule: ' + err.message, 'error');
      })
      .then(function () {
        saveBtn.disabled = false;
      });
  }

  function scheduleAction(name, action) {
    api('/api/schedules/' + encodeURIComponent(name) + '/' + action,
        { method: 'POST' })
      .then(function () {
        toast('Schedule "' + name + '": ' + action + ' OK', 'success');
        if (action === 'run') {
          navigate('targets');
          $('update-output').innerHTML = '';
          $('update-output-card').style.display = '';
          updateStatusBadge('running', 'Running schedule...');
          state.updateRunning = true;
        }
        fetchSchedules().then(renderSchedules);
        checkUpdateStatus();
      })
      .catch(function (err) {
        toast('Failed: ' + err.message, 'error');
      });
  }

  function scheduleDelete(name) {
    api('/api/schedules/' + encodeURIComponent(name), { method: 'DELETE' })
      .then(function () {
        toast('Schedule "' + name + '" deleted', 'success');
        delete state.expandedSchedules[name];
        fetchSchedules().then(renderSchedules);
      })
      .catch(function (err) {
        toast('Failed to delete: ' + err.message, 'error');
      });
  }

  function updateScheduleFormTargetState() {
    var disabled = $('sched-all').checked;
    ['sched-group-compose', 'sched-group-quadlet'].forEach(function (id) {
      $(id).disabled = disabled;
    });
    $('sched-targets').querySelectorAll('input').forEach(function (cb) {
      cb.disabled = disabled;
    });
    $('sched-targets').classList.toggle('disabled', disabled);
  }

  function renderScheduleFormTargets() {
    var container = $('sched-targets');
    if (!container) return;
    container.innerHTML = '';
    state.targets.forEach(function (t) {
      var label = el('label', 'target-checkbox');
      var cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.value = t.name;
      cb.dataset.type = t.type;
      cb.addEventListener('change', function () {
        label.classList.toggle('checked', cb.checked);
        var group = $(t.type === 'compose' ? 'sched-group-compose' : 'sched-group-quadlet');
        updateScheduleGroup(group, container);
      });
      label.appendChild(cb);
      label.appendChild(el('span', '', t.name));
      container.appendChild(label);
    });
    updateScheduleGroup($('sched-group-compose'), container);
    updateScheduleGroup($('sched-group-quadlet'), container);
    updateScheduleFormTargetState();
  }

  function createSchedule(e) {
    e.preventDefault();
    var targets = [];
    if ($('sched-all').checked) {
      targets = ['*'];
    } else {
      ['sched-group-compose', 'sched-group-quadlet'].forEach(function (id) {
        appendScheduleGroupTargets(targets, $('sched-targets'), $(id));
      });
      if (!targets.length) {
        toast('Select at least one app group or target, or "All"', 'error');
        return;
      }
    }
    var body = {
      name: $('sched-name').value.trim(),
      calendar: $('sched-calendar').value.trim() || null,
      interval: $('sched-interval').value.trim() || null,
      targets: targets,
      dry_run: $('sched-dry-run').checked,
      force: $('sched-force').checked,
      strict: $('sched-strict').checked,
      prune: $('sched-prune').checked,
      disabled: $('sched-disabled').checked,
    };
    api('/api/schedules', { method: 'POST', body: body })
      .then(function () {
        toast('Schedule "' + body.name + '" created', 'success');
        $('form-schedule').reset();
        renderScheduleFormTargets();
        $('schedule-form-card').classList.add('hidden');
        fetchSchedules().then(renderSchedules);
      })
      .catch(function (err) {
        toast('Failed to create schedule: ' + err.message, 'error');
      });
  }

  // ---------- Config / Settings ----------

  function loadConfig() {
    api('/api/config').then(function (data) {
      state.config = data;
      $('set-discord').value = '';
      $('set-discord').placeholder = data.discord_webhook_set
        ? data.discord_webhook : 'https://discord.com/api/webhooks/...';
      $('hint-discord').textContent = data.discord_webhook_set
        ? 'Currently set: ' + data.discord_webhook + ' (enter new value to change)'
        : 'Not set';
      $('set-github').value = '';
      $('set-github').placeholder = data.github_token_set ? data.github_token : 'ghp_...';
      $('hint-github').textContent = data.github_token_set
        ? 'Currently set: ' + data.github_token + ' (enter new value to change)'
        : 'Not set (rate limits apply)';
      $('set-health-timeout').value = data.health_timeout;
      $('set-notify-success').checked = data.notify_success;
    }).catch(function (err) {
      toast('Failed to load config: ' + err.message, 'error');
    });
  }

  function saveSettings(e) {
    e.preventDefault();
    var body = {
      notify_success: $('set-notify-success').checked,
      health_timeout: parseInt($('set-health-timeout').value, 10) || 60,
    };
    var discord = $('set-discord').value.trim();
    if (discord) body.discord_webhook = discord;
    var github = $('set-github').value.trim();
    if (github) body.github_token = github;

    api('/api/config', { method: 'POST', body: body })
      .then(function () {
        toast('Settings saved', 'success');
        loadConfig();
      })
      .catch(function (err) {
        toast('Failed to save: ' + err.message, 'error');
      });
  }

  function testDiscord() {
    var button = $('btn-test-discord');
    button.disabled = true;
    button.textContent = 'Testing...';
    api('/api/config/test-discord', {
      method: 'POST',
      body: { webhook: $('set-discord').value.trim() },
    }).then(function (data) {
      toast(data.message || 'Test message sent to Discord.', 'success');
    }).catch(function (err) {
      toast('Discord test failed: ' + err.message, 'error');
    }).then(function () {
      button.disabled = false;
      button.textContent = 'Test';
    });
  }

  // ---------- Init ----------

  function init() {
    api('/api/auth/status').then(function (data) {
      state.hasUsers = data.has_users;
      if (data.authenticated) {
        showMainView();
      } else {
        showAuthView();
      }
    }).catch(function () {
      showAuthView();
    });

    // Auth
    $('form-auth').addEventListener('submit', handleAuthSubmit);
    $('btn-logout').addEventListener('click', handleLogout);

    // Navigation
    document.querySelectorAll('.nav-link').forEach(function (link) {
      link.addEventListener('click', function (e) {
        e.preventDefault();
        navigate(link.dataset.view);
      });
    });

    // Targets
    $('target-search').addEventListener('input', function (e) {
      state.targetSearch = e.target.value;
      renderTargets();
    });
    $('btn-refresh-targets').addEventListener('click', refreshAll);
    $('btn-update-all').addEventListener('click', function () {
      runUpdate([], true);
    });
    $('btn-update-selected').addEventListener('click', function () {
      var selected = getSelectedTargets();
      if (!selected.length) {
        toast('Select at least one target first', 'error');
        return;
      }
      runUpdate(selected, false);
    });

    // Jobs
    $('btn-refresh-jobs').addEventListener('click', function () {
      loadJobs();
    });

    // Schedules
    $('btn-new-schedule').addEventListener('click', function () {
      $('schedule-form-card').classList.toggle('hidden');
    });
    $('btn-cancel-schedule').addEventListener('click', function () {
      $('schedule-form-card').classList.add('hidden');
    });
    $('sched-all').addEventListener('change', updateScheduleFormTargetState);
    ['sched-group-compose', 'sched-group-quadlet'].forEach(function (id) {
      $(id).addEventListener('change', function () {
        toggleScheduleGroup(this, $('sched-targets'));
      });
    });
    $('form-schedule').addEventListener('submit', createSchedule);

    // Settings
    $('form-settings').addEventListener('submit', saveSettings);
    $('btn-test-discord').addEventListener('click', testDiscord);

    // Poll update status periodically
    setInterval(function () {
      if (!state.authenticated) return;
      checkUpdateStatus();
      if (state.currentView === 'jobs') loadJobs(true);
    }, 5000);
  }

  document.addEventListener('DOMContentLoaded', init);
})();
