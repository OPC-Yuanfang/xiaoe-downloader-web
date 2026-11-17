(() => {
  'use strict';
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const paths = {
    archive:'M4 8h16v13H4zM3 3h18v5H3zM9 12h6', download:'M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5',sliders:'M4 7h4m4 0h8M4 17h8m4 0h4M8 4v6m4 4v6m4-6v6',link:'M10 13a5 5 0 0 0 7 .3l3-3a5 5 0 0 0-7-7l-2 2M14 11a5 5 0 0 0-7-.3l-3 3a5 5 0 0 0 7 7l2-2',shield:'M12 3 4 6v6c0 5 8 9 8 9s8-4 8-9V6zM8 12l3 3 5-6',help:'M9.1 9a3 3 0 1 1 5.8 1c-.7 1.3-2.9 1.7-2.9 4M12 17h.01M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0', 'arrow-up-right':'M7 17 17 7M7 7h10v10',home:'M3 10 12 3l9 7M5 9v12h14V9M9 21v-7h6v7','chevron-down':'m6 9 6 6 6-6',plus:'M12 5v14M5 12h14',layers:'m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5',activity:'M2 12h4l3-9 6 18 3-9h4','check-circle':'m8 12 3 3 5-6M22 12a10 10 0 1 1-4-8','hard-drive':'M5 4h14l3 9v6H2v-6zM2 13h20M6 16h.01M10 16h.01','user-check':'M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2M13 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0m3 4 2 2 4-4','external-link':'M15 3h6v6m0-6L11 13M10 3H4v17h17v-7',refresh:'M20 7v5h-5M4 17v-5h5M5.2 7a8 8 0 0 1 13.2-2L20 7M4 17l1.6 2A8 8 0 0 0 19 17',search:'M21 21l-5-5M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0',rotate:'M3 10a9 9 0 1 1 1 7M3 4v6h6',folder:'M3 7V4h6l3 3h9v14H3z',sparkles:'m12 3 2.7 6.3L21 12l-6.3 2.7L12 21l-2.7-6.3L3 12l6.3-2.7z','arrow-right':'M4 12h16m-6-6 6 6-6 6',x:'M6 6l12 12M6 18 18 6',upload:'M12 16V3m-5 5 5-5 5 5M4 16v5h16v-5',info:'M12 11v6m0-10h.01M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0','wifi-off':'m2 2 20 20M8.5 8.5a14 14 0 0 1 12.7 2.3M2.8 10.8a14 14 0 0 1 3-1.9M6 14a9 9 0 0 1 8.9-1.8M10 17a4 4 0 0 1 4 0M12 21h.01',video:'M4 3h11l5 5v13H4zM14 3v6h6M9 12l5 3-5 3z',play:'m8 4 12 8-12 8z',pause:'M7 4h3v16H7zM14 4h3v16h-3z',trash:'M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7',copy:'M8 8h13v13H8zM4 16H2V2h14v2','alert-circle':'M12 7v6m0 4h.01M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0'
  };
  paths.more = 'M5 12h.01M12 12h.01M19 12h.01';
  function icon(name, cls = '') { return `<svg ${cls ? `class="${cls}"` : ''} viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[name] || paths.info}"/></svg>`; }
  $$('[data-icon]').forEach(el => { el.innerHTML = icon(el.dataset.icon); });
  const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const ACTIVE = ['queued','resolving','downloading','merging'];
  const ATTENTION = ['error','needs_auth','paused'];
  const STATUS = {queued:'等待下载',resolving:'解析课程中',downloading:'正在下载',merging:'正在封装',paused:'已暂停',completed:'已完成',error:'下载失败',needs_auth:'需要登录'};
  const prefKey = 'course-archive-connection';
  let stored = {};
  try { stored = JSON.parse(localStorage.getItem(prefKey) || '{}'); } catch (_) {}
  const defaultBase = window.COURSE_ARCHIVE_CONFIG?.apiBase || (location.protocol === 'http:' ? location.origin : 'http://127.0.0.1:8765');
  let connection = {base:stored.base || defaultBase,token:stored.token || ''};
  let snapshot = null, filter = 'all', search = '', pollBusy = false, connected = false, initialized = false;
  let renderedTasks = '', refreshId = null, lastCourseURL = '', toastTimer, pollingTimer, openTrigger;
  let loginTaskId = '', loginRequestPending = false, loginOperationId = null;
  let loginSelectionVersion = 0, latestLoginOperation = null;

  function apiURL(path) { return connection.base.replace(/\/+$/, '') + path; }
  async function api(path, options = {}) {
    const {body, timeout = 12000, ...rest} = options;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeout);
    const headers = {...(body !== undefined ? {'Content-Type':'application/json'} : {}),...(connection.token ? {'X-API-Token':connection.token} : {}),...rest.headers};
    try {
      const response = await fetch(apiURL(path), {...rest,headers,body:body === undefined ? undefined : JSON.stringify(body),signal:controller.signal,credentials:'omit'});
      let data;
      try { data = await response.json(); } catch (_) { throw new Error('服务返回了无法识别的响应，请检查服务地址。'); }
      if (!response.ok) throw new Error(data.error || `请求失败（${response.status}）`);
      return data;
    } catch (error) {
      if (error.name === 'AbortError') throw new Error('连接超时，请确认下载服务已启动。');
      if (error instanceof TypeError) throw new Error('无法连接下载服务，请检查地址、浏览器本地网络权限和服务的跨域设置。');
      throw error;
    } finally { clearTimeout(timer); }
  }
  function notify(message, error = false) {
    clearTimeout(toastTimer);
    $('#toast-region').innerHTML = `<div class="toast ${error ? 'error' : ''}">${icon(error ? 'alert-circle' : 'check-circle')}<span>${escape(message)}</span></div>`;
    toastTimer = setTimeout(() => { $('#toast-region').innerHTML = ''; }, 5500);
  }
  function showError(id, message) { const el = $(`#${id}`); el.textContent = message; el.hidden = !message; }
  async function withButton(button, action, errorId) {
    if (button.disabled) return;
    button.disabled = true;
    button.setAttribute('aria-busy','true');
    if (errorId) showError(errorId, '');
    try { return await action(); }
    catch (error) { errorId ? showError(errorId,error.message) : notify(error.message,true); }
    finally { button.disabled = false; button.removeAttribute('aria-busy'); }
  }
  function formatBytes(number, compact = false) {
    const n = Math.max(0, Number(number) || 0), units = ['B','KB','MB','GB','TB'];
    const index = n ? Math.min(Math.floor(Math.log(n)/Math.log(1024)), units.length-1) : 0;
    const value = n / 1024 ** index;
    return {value:index ? value.toFixed(value >= 100 ? 0 : 1) : String(Math.round(value)),unit:units[index],text:`${index ? value.toFixed(value >= 100 ? 0 : 1) : Math.round(value)}${compact ? '' : ' '}${units[index]}`};
  }
  function safeSource(url) { try { const u = new URL(url); return `${u.hostname}${u.pathname}`; } catch (_) { return '课程媒体'; } }
  function taskMatches(task) {
    const status = task.status;
    return (filter === 'all' || (filter === 'active' && ACTIVE.includes(status)) || (filter === 'completed' && status === 'completed') || (filter === 'attention' && ATTENTION.includes(status))) && (!search || `${task.title || ''} ${safeSource(task.url || '')}`.toLowerCase().includes(search));
  }
  function isMediaSource(url) {
    try { return /\.(m3u8|mp4)$/i.test(new URL(url).pathname); }
    catch (_) { return false; }
  }
  function canLogin(task) {
    return task.can_login !== false && !isMediaSource(task.url || '');
  }
  function pendingCourse(task) {
    return canLogin(task) && task.error_code !== 'media_authorization' && (task.status === 'needs_auth' || ['browser_unavailable', 'browser_connection'].includes(task.error_code));
  }
  function taskButton(task, action, label, name, primary = false) {
    const hints = {reveal:'在文件夹中选中视频文件',watch:'在浏览器中打开课程播放页面',audio:'导出为 MP3 音频，保存在视频旁边','audio-reveal':'在文件夹中选中 MP3 音频',copy:'复制视频的本地路径',delete:'只移除记录，保留已下载文件',refresh:'更新失效的播放地址并保留下载进度'};
    return `<button title="${escape(hints[action] || label)}" class="button${primary ? ' primary' : ''}" data-task-action="${action}" data-task-id="${escape(task.id)}"${connected ? '' : ' disabled'}>${icon(name)}${label}</button>`;
  }
  function taskProblem(task) {
    if (task.error_code === 'media_authorization') return '播放地址需要刷新，点击重试会自动重新解析并保留已有进度。';
    if (task.error_code === 'unsupported_url') return '请检查课程链接，或补充可播放的媒体地址。';
    if (pendingCourse(task) && ['browser_unavailable','browser_connection'].includes(task.error_code)) return '读取课程页面失败，请重试；已有登录信息会自动复用。';
    if (task.status === 'needs_auth' && canLogin(task) && task.error_code !== 'media_authorization') return '此链接需要登录或重新读取播放地址，登录后重试即可。';
    if (task.status === 'needs_auth') return '播放链接可能已过期，请更新同一视频的播放地址。';
    if (task.status === 'error') return '下载未完成，可以重试或更新播放链接。';
    return '';
  }
  function taskDate(task) {
    const isLive = Boolean(task.live_started_at);
    const value = isLive ? task.live_started_at : task.created_at;
    const date = new Date(value);
    if (!value || Number.isNaN(date.getTime())) return '';
    const parts = new Intl.DateTimeFormat('zh-CN', {timeZone:'Asia/Shanghai', year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', hourCycle:'h23'}).formatToParts(date);
    const part = name => parts.find(item => item.type === name)?.value || '';
    const label = `${part('year')}-${part('month')}-${part('day')} ${part('hour')}:${part('minute')}`;
    return `<time class="task-date" datetime="${escape(date.toISOString())}" title="${isLive ? '直播时间' : '添加时间'}（北京时间）">${label}</time>`;
  }
  function renderTask(task) {
    const progress = Math.min(100, Math.max(0, Number(task.progress) || 0));
    let status = STATUS[task.status] || task.status || '等待下载';
    if (task.error_code === 'media_authorization') status = '播放地址需更新';
    if (task.error_code === 'unsupported_url') status = '链接待检查';
    if (pendingCourse(task)) status = ['browser_unavailable','browser_connection'].includes(task.error_code) ? '读取页面失败' : '需要登录或重试';
    const bytes = `${formatBytes(task.downloaded_bytes).text}${task.total_bytes ? ` / ${formatBytes(task.total_bytes).text}` : ''}`;
    const speed = Number(task.speed || task.speed_bytes || 0);
    const hasProgress = progress > 0 || Number(task.downloaded_bytes) > 0;
    const showTransfer = task.status !== 'completed' && (['downloading', 'merging'].includes(task.status) || hasProgress);
    const problem = taskProblem(task);
    const audioError = task.audio_error?.startsWith('MP3 已移动或删除') ? '' : task.audio_error;
    let actions = '';
    if (ACTIVE.includes(task.status)) actions += taskButton(task,'pause','暂停','pause');
    if (task.status === 'paused') actions += taskButton(task,'resume','继续下载','play',true);
    const primaryRefresh = task.error_code === 'unsupported_url' || (task.status === 'needs_auth' && !canLogin(task));
    if (primaryRefresh) actions += taskButton(task,'refresh','更新播放链接','link',true);
    else if (pendingCourse(task)) {
      actions += taskButton(task,'retry','重试','refresh',true);
      actions += taskButton(task,'login','登录','user-check');
    }
    else if (task.status === 'error' || task.error_code === 'media_authorization') actions += taskButton(task,'retry','重试','refresh',true);
    if (task.status === 'completed') {
      actions += taskButton(task,'reveal','打开文件夹','folder',true);
      if (canLogin(task)) actions += taskButton(task,'watch','在线观看','external-link');
      if (['queued','exporting'].includes(task.audio_status)) {
        const label = task.audio_status === 'queued' ? 'MP3 排队中' : `MP3 导出中 ${Number(task.audio_progress || 0).toFixed(0)}%`;
        actions += `<button class="button" disabled aria-busy="true">${icon('refresh')}${escape(label)}</button>`;
      } else if (task.audio_status === 'completed') {
        actions += taskButton(task,'audio-reveal','定位 MP3','folder');
      } else {
        actions += taskButton(task,'audio','导出 MP3','download');
      }
    }

    if (task.status !== 'completed' && canLogin(task)) actions += taskButton(task,'watch','在线观看','external-link');

    let menu = '';
    if (ATTENTION.includes(task.status) && !primaryRefresh) menu += taskButton(task,'refresh','更新播放链接','link');
    if (task.status === 'completed') menu += taskButton(task,'copy','复制路径','copy');
    if (!ACTIVE.includes(task.status)) menu += taskButton(task,'delete','移除记录','trash');
    if (menu) actions += `<details class="task-more"><summary class="icon-button" aria-label="更多操作：${escape(task.title || '课程')}" title="更多操作">${icon('more')}<span class="more-label">更多</span></summary><div class="task-menu">${menu}</div></details>`;

    const result = task.status === 'completed' ? `<div class="task-result"><span>视频已保存 · ${escape(formatBytes(task.downloaded_bytes).text)}</span>${task.audio_status === 'completed' ? '<span class="audio-ready">MP3 已导出</span>' : ''}</div>` : '';
    const transfer = showTransfer ? `
      <div class="task-transfer">
        <progress class="task-progress" aria-label="${escape(task.title || '课程')}下载进度" max="100" value="${progress.toFixed(2)}">${progress.toFixed(1)}%</progress>
        <div class="task-meta"><span>${escape(bytes)}${speed && task.status === 'downloading' ? ` · ${formatBytes(speed).text}/s` : ''}</span><span>${progress.toFixed(1)}%</span></div>
      </div>` : '';
    const note = problem ? `<div class="task-problem"><span>${icon('info')}</span><p>${escape(problem)}</p>${task.error ? `<details class="task-error-details"><summary>详情</summary><p>${escape(task.error)}</p></details>` : ''}</div>` : '';
    const waiting = task.status === 'queued' ? '<p class="task-waiting">等待下载名额，轮到后会自动开始</p>' : task.status === 'resolving' ? '<p class="task-waiting">正在读取课程链接，自动复用已有登录信息</p>' : task.status === 'paused' && !hasProgress ? '<p class="task-waiting">任务已暂停，随时可以继续</p>' : '';
    return `<article class="task-row ${escape(task.status)}">
      <div class="task-icon">${icon(task.status === 'completed' ? 'check-circle' : 'video')}</div>
      <div class="task-body">
        <div class="task-title-line"><div class="task-title-copy"><h3>${escape(task.title || '等待解析课程名称')}</h3>${taskDate(task)}</div><span class="task-status ${escape(task.status)}">${escape(status)}</span></div>
        <span class="task-url" title="${escape(safeSource(task.url || ''))}">${escape(safeSource(task.url || ''))}</span>
        ${transfer}${note}${waiting}${audioError ? `<p class="task-error">音频：${escape(audioError)}</p>` : ''}
      </div>
      <div class="task-footer">${result}<div class="task-actions">${actions}</div></div>
    </article>`;
  }
  function renderTasks() {
    const tasks = snapshot?.tasks || [], matching = tasks.filter(taskMatches);
    const signature = JSON.stringify([matching,filter,search,connected]);
    if (signature === renderedTasks) return;
    renderedTasks = signature;
    const focus = document.activeElement;
    const action = focus?.dataset.taskAction, id = focus?.dataset.taskId;
    if (!matching.length) {
      const hasTasks = tasks.length > 0;
      $('#task-list').innerHTML = `<div class="empty-state"><div class="empty-illustration">${icon(hasTasks ? 'search' : 'archive')}</div><h3>${hasTasks ? '没有找到匹配的课程' : '添加第一条课程链接'}</h3><p>${hasTasks ? '试试其他筛选条件，或换一个课程关键词。' : '粘贴课程链接或导入 TXT 文件，开始建立自己的课程资料库。'}</p>${hasTasks ? '<button class="button" data-action="clear-filter">查看全部任务</button>' : `<button class="button" data-open="import-dialog">${icon('plus')}添加链接</button>`}</div>`;
    } else $('#task-list').innerHTML = matching.map(renderTask).join('');
    if (action && id) $(`[data-task-action="${CSS.escape(action)}"][data-task-id="${CSS.escape(id)}"]`)?.focus({preventScroll:true});
  }
  function renderState() {
    const tasks = snapshot?.tasks || [], settings = snapshot?.settings || {}, auth = snapshot?.auth || {};
    const active = tasks.filter(t => ACTIVE.includes(t.status)).length, completed = tasks.filter(t => t.status === 'completed').length;
    $('#stat-total').innerHTML = `${tasks.length}<span>个</span>`;
    $('#stat-active').innerHTML = `${active}<span>个</span>`;
    $('#stat-completed').innerHTML = `${completed}<span>个</span>`;
    const bytes = formatBytes(tasks.reduce((n,t)=>n+(Number(t.downloaded_bytes)||0),0));
    $('#stat-bytes').innerHTML = `${bytes.value}<span>${bytes.unit}</span>`;
    $('#nav-count').textContent = tasks.length;
    $('#queue-summary').textContent = `${tasks.length} 个任务`;
    $('#count-all').textContent = tasks.length;
    $('#count-active').textContent = active;
    $('#count-completed').textContent = completed;
    $('#count-attention').textContent = tasks.filter(t => ATTENTION.includes(t.status)).length;
    $('#preference-parallel').textContent = settings.parallel_downloads ?? '—';
    $('#preference-workers').textContent = settings.segment_workers ?? '—';
    $('#preference-directory').textContent = settings.output_dir || '连接服务后显示';
    $('#preference-directory').title = settings.output_dir || '';
    const needsLogin = tasks.filter(task => task.status === 'needs_auth' && canLogin(task) && task.error_code !== 'media_authorization');
    $('.auth-banner').hidden = !needsLogin.length;
    $('#auth-heading').textContent = '部分链接需要登录或重试';
    $('#auth-description').textContent = '已有登录会自动复用。需要登录时，打开对应课程页面完成登录即可。';
    $('#auth-button-label').textContent = '登录';
    renderLoginState(auth);
    renderTasks();
  }
  function setConnected(value, error = '') {
    const changed = connected !== value;
    connected = value;
    $('#connection-pill').classList.toggle('online',value);
    $('#connection-pill').classList.toggle('offline',!value);
    $('#connection-label').textContent = value ? '下载服务已连接' : '下载服务未连接';
    $('#connection-alert').hidden = value;
    if (error) $('#connection-error').textContent = error;
    if (changed) {
      renderTasks();
      renderLoginState(snapshot?.auth || {});
    }
  }
  async function poll() {
    if (pollBusy) return;
    pollBusy = true;
    try { snapshot = await api('/api/state',{timeout:6500}); setConnected(true); renderState(); }
    catch (error) { setConnected(false,error.message); if (!initialized) renderTasks(); }
    finally { initialized = true; pollBusy = false; }
  }
  function prepareLogin(task) {
    const candidates = (snapshot?.tasks || []).filter(item => canLogin(item) && item.status !== 'completed');
    const previous = loginTaskId;
    $('#login-task').innerHTML = candidates.map(item => `<option value="${escape(item.id)}">${escape(item.title || '未命名课程')} · ${escape(safeSource(item.url))}</option>`).join('') + '<option value="">使用其他课程链接</option>';
    $('#login-task-field').hidden = !candidates.length;
    const chosen = task || candidates.find(item => item.id === previous) || candidates.find(item => item.status === 'needs_auth') || candidates[0];
    $('#login-task').value = chosen?.id || '';
    void selectLoginTask(chosen?.id || '');
  }
  async function selectLoginTask(identifier) {
    const selection = ++loginSelectionVersion;
    loginTaskId = identifier;
    // A successful window from another course is not this selection's result.
    loginOperationId = `selection-${selection}`;
    latestLoginOperation = {state: 'idle', message: ''};
    showError('login-error', '');
    const task = (snapshot?.tasks || []).find(item => item.id === identifier);
    $('#login-url').readOnly = Boolean(task);
    $('#login-url').value = task?.url || lastCourseURL || '';
    $('#login-manual').innerHTML = `${icon('link')}${task ? '手动填入此课程的播放链接' : '手动导入播放链接'}`;
    updateLoginExternalLink();
    renderLoginState(snapshot?.auth || {});
    if (!task) return;
    try {
      const source = await api(`/api/tasks/${encodeURIComponent(identifier)}/source`);
      if (selection !== loginSelectionVersion) return;
      $('#login-url').value = source.url;
      updateLoginExternalLink();
    } catch (error) {
      if (selection === loginSelectionVersion) showError('login-error', `读取课程链接失败：${error.message}。仍可使用此任务打开官方窗口。`);
    }
  }
  function updateLoginExternalLink() {
    const link = $('#login-external-link');
    let url;
    try {
      url = new URL($('#login-url').value.trim());
      if (url.protocol !== 'https:' || url.username || url.password || isMediaSource(url.href)) url = null;
    } catch (_) { url = null; }
    link.hidden = !url;
    $('#login-external-hint').hidden = !url;
    if (url) link.href = url.href;
    else link.removeAttribute('href');
  }
  function renderLoginState(auth = {}) {
    let operation = auth.login || auth;
    const hasCurrentOperation = !loginOperationId || !operation.id || operation.id === loginOperationId;
    if (hasCurrentOperation) latestLoginOperation = operation;
    else if (latestLoginOperation) operation = latestLoginOperation;
    const state = loginRequestPending ? 'opening' : operation.state;
    const busy = state === 'opening';
    const failed = state === 'error' || state === 'unavailable';
    const ready = state === 'ready' || (!auth.login && auth.opened && state !== 'error');
    const box = $('#login-launch-status');
    box.classList.toggle('is-opening', busy);
    box.classList.toggle('is-error', failed);
    box.classList.toggle('is-ready', ready);
    box.setAttribute('aria-busy', String(busy));
    const title = busy ? '正在打开课程窗口…' : failed ? '课程窗口未能打开' : ready ? '课程窗口已打开' : !connected ? '请先连接下载服务' : '准备打开课程窗口';
    const message = loginRequestPending ? '正在向下载服务请求打开独立 Chrome 窗口，请稍候。' : (busy || failed || ready) ? operation.message || auth.message || '' : '点击下方按钮后，在弹出的 Chrome 窗口中完成微信扫码或手动登录。';
    $('#login-state-title').textContent = title;
    $('#login-status').textContent = message;
    $('#login-state-icon').innerHTML = icon(busy ? 'refresh' : failed ? 'alert-circle' : ready ? 'check-circle' : 'external-link');
    $('#login-open-icon').innerHTML = icon(busy ? 'refresh' : 'external-link');
    const openButton = $('#login-open-button');
    openButton.disabled = busy || !connected;
    openButton.setAttribute('aria-busy', String(busy));
    $('#login-open-label').textContent = busy ? '正在打开…' : failed ? '重新打开' : ready ? '重新打开' : '打开登录页';
    $('#login-continue').hidden = !loginTaskId;
    $('#login-continue').disabled = !connected || busy;
    $('#login-continue-label').textContent = '已登录，继续下载';
  }
  function openDialog(id, trigger, loginTask = null) {
    const dialog = $(`#${id}`);
    if (!dialog) return;
    openTrigger = trigger || document.activeElement;
    $$('.form-error',dialog).forEach(el => { el.hidden = true; el.textContent = ''; });
    if (id === 'settings-dialog' && snapshot?.settings) {
      $('#setting-parallel').value = snapshot.settings.parallel_downloads;
      $('#setting-workers').value = snapshot.settings.segment_workers;
      $('#setting-directory').value = snapshot.settings.output_dir;
    }
    if (id === 'connection-dialog') { $('#connection-url').value = connection.base; $('#connection-token').value = connection.token; }
    if (id === 'login-dialog') prepareLogin(loginTask);
    if (!dialog.open) dialog.showModal();
  }
  function closeDialog(dialog) { dialog?.close(); }
  $$('dialog').forEach(dialog => {
    dialog.addEventListener('close',()=>{ if (openTrigger?.isConnected) openTrigger.focus({preventScroll:true}); });
    dialog.addEventListener('click',e=>{ if (e.target === dialog) {const r = dialog.getBoundingClientRect();if(e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) closeDialog(dialog);} });
  });
  document.addEventListener('click',e=>{
    const menu = e.target.closest('.task-more');
    $$('.task-more[open]').forEach(item => { if (item !== menu) item.open = false; });
    const open = e.target.closest('[data-open]');
    if (open) { e.preventDefault(); openDialog(open.dataset.open,open); return; }
    const close = e.target.closest('[data-close]');
    if (close) { e.preventDefault(); closeDialog(close.closest('dialog')); return; }
    const action = e.target.closest('[data-action]');
    if (action) {
      if (['queue','clear-filter'].includes(action.dataset.action)) { filter = 'all'; search = ''; $('#task-search').value = ''; updateFilters(); $('#main').scrollIntoView({behavior:window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth'}); }
      return;
    }
    const taskButtonEl = e.target.closest('[data-task-action]');
    if (taskButtonEl) void onTaskAction(taskButtonEl);
  });
  document.addEventListener('keydown', event => {
    const openMenus = $$('.task-more[open]');
    if (event.key === 'Escape' && openMenus.length) {
      event.preventDefault();
      openMenus.forEach(menu => { menu.open = false; });
    }
  });
  function updateFilters() { $$('.filter').forEach(el => { const selected = el.dataset.filter === filter; el.classList.toggle('active',selected); el.setAttribute('aria-pressed',String(selected)); }); renderTasks(); }
  $$('.filter').forEach(el=>el.addEventListener('click',()=>{filter=el.dataset.filter;updateFilters();}));
  $('#task-search').addEventListener('input',e=>{search=e.target.value.trim().toLowerCase();renderTasks();});
  $('#refresh-button').addEventListener('click',e=>withButton(e.currentTarget,async()=>{await poll();if(connected)notify('下载队列已更新');}));

  function importURLs() { return $('#import-urls').value.split(/[\r\n]+/).map(s=>s.trim()).filter(s=>s && !s.startsWith('#')); }
  $('#import-urls').addEventListener('input',()=>{$('#import-count').textContent=`${importURLs().length} 个链接`;});
  $('#import-file').addEventListener('change',async e=>{
    const file = e.target.files[0]; if(!file)return;
    try {
      if(file.size>2*1024*1024)throw new Error('TXT 文件过大，请使用 2 MB 以内的链接清单。');
      const text = await file.text();
      $('#import-urls').value = [$('#import-urls').value.trim(),text.trim()].filter(Boolean).join('\n');
      $('#import-urls').dispatchEvent(new Event('input'));
    } catch(error){showError('import-error',error.message);}
    e.target.value='';
  });
  $('#import-form').addEventListener('submit',e=>{e.preventDefault();withButton(e.submitter,async()=>{
    const urls=importURLs();if(!urls.length)throw new Error('请至少填写一个课程链接。');
    if(urls.length>500)throw new Error('一次最多导入 500 个链接，请分批导入。');
    lastCourseURL = urls.find(url => !/\.(m3u8|mp4)(\?|$)/i.test(url)) || lastCourseURL;
    const payload={urls};const referer=$('#import-referer').value.trim(),segment=$('#import-segment')?.value.trim();if(referer)payload.referer=referer;if(segment)payload.segment_reference=segment;
    const result=await api('/api/tasks',{method:'POST',body:payload});
    const count=value=>Array.isArray(value)?value.length:Number(value)||0;
    const added=count(result.added),duplicates=count(result.duplicates),rejected=count(result.rejected);
    await poll();
    if(rejected){const details=Array.isArray(result.rejected)?result.rejected.slice(0,3).map(r=>typeof r==='string'?r:r.error).join('；'):'';showError('import-error',`已加入 ${added} 个任务，跳过 ${duplicates} 个重复链接，${rejected} 个链接未能添加。${details}`);notify(`已加入 ${added} 个下载任务`);return;}
    closeDialog($('#import-dialog'));$('#import-urls').value='';$('#import-urls').dispatchEvent(new Event('input'));
    notify(`已加入 ${added} 个任务${duplicates?`，跳过 ${duplicates} 个重复链接`:''}`);
  },'import-error');});
  $('#settings-form').addEventListener('submit',e=>{e.preventDefault();withButton(e.submitter,async()=>{
    await api('/api/settings',{method:'PATCH',body:{output_dir:$('#setting-directory').value.trim(),parallel_downloads:Number($('#setting-parallel').value),segment_workers:Number($('#setting-workers').value)}});
    closeDialog($('#settings-dialog'));await poll();notify('下载设置已保存');
  },'settings-error');});
  $('#pick-directory').addEventListener('click',e=>withButton(e.currentTarget,async()=>{
    const result=await api('/api/folders/pick',{method:'POST',body:{},timeout:120000});
    if(result.path)$('#setting-directory').value=result.path;
    else if(result.error)throw new Error(result.error);
    else if(result.message){showError('settings-error',result.message);$('#setting-directory').focus();}
  },'settings-error'));
  $('#connection-form').addEventListener('submit',e=>{e.preventDefault();withButton(e.submitter,async()=>{
    const base=$('#connection-url').value.trim().replace(/\/+$/,'');let parsed;try{parsed=new URL(base);}catch(_){throw new Error('请输入完整的 HTTP 或 HTTPS 服务地址。');}
    if(!['http:','https:'].includes(parsed.protocol)||parsed.username||parsed.password||parsed.search||parsed.hash)throw new Error('服务地址须为 HTTP 或 HTTPS，不包含密码、查询参数或锚点。');
    const previous=connection;connection={base,token:$('#connection-token').value.trim()};
    try{const state=await api('/api/state',{timeout:8000});snapshot=state;setConnected(true);renderState();try{localStorage.setItem(prefKey,JSON.stringify(connection));}catch(_){}closeDialog($('#connection-dialog'));notify('已连接下载服务');}
    catch(error){connection=previous;throw error;}
  },'connection-form-error');});
  $('#login-task').addEventListener('change', event => { void selectLoginTask(event.target.value); });
  $('#login-url').addEventListener('input', updateLoginExternalLink);
  $('#login-form').addEventListener('submit', async event => {
    event.preventDefault();
    if (loginRequestPending || $('#login-open-button').disabled) return;
    showError('login-error', '');
    loginRequestPending = true;
    renderLoginState(snapshot?.auth || {});
    try {
      const body = loginTaskId ? {task_id: loginTaskId} : {url: $('#login-url').value.trim()};
      const result = await api('/api/auth/open', {method: 'POST', body, timeout: 30000});
      loginOperationId = result.login?.id || null;
      if (snapshot) snapshot.auth = result;
      loginRequestPending = false;
      renderLoginState(result);
      await poll();
    } catch (error) {
      loginRequestPending = false;
      renderLoginState({login: {state: 'error', message: error.message}});
      showError('login-error', error.message);
    }
  });
  $('#login-continue').addEventListener('click', event => withButton(event.currentTarget, async () => {
    if (!loginTaskId) return;
    await api(`/api/tasks/${encodeURIComponent(loginTaskId)}/retry`, {method:'POST',body:{}});
    closeDialog($('#login-dialog'));
    await poll();
    notify('正在重新读取此链接，已有登录会自动复用');
  }, 'login-error'));
  $('#login-manual').addEventListener('click', () => {
    const task = (snapshot?.tasks || []).find(item => item.id === loginTaskId);
    if (task && ACTIVE.includes(task.status)) {
      showError('login-error', '此任务仍在运行。请先在队列中暂停，再更新播放链接。');
      return;
    }
    closeDialog($('#login-dialog'));
    if (task) {
      refreshId = task.id;
      $('#refresh-form').reset();
      openDialog('refresh-dialog');
    } else openDialog('import-dialog');
  });
  $('#refresh-form').addEventListener('submit',e=>{e.preventDefault();withButton(e.submitter,async()=>{
    if(!refreshId)throw new Error('请选择需要更新链接的任务。');
    const body={media_url:$('#refresh-url').value.trim(),segment_reference:$('#refresh-segment').value.trim()};const referer=$('#refresh-referer').value.trim();if(referer)body.referer=referer;
    await api(`/api/tasks/${encodeURIComponent(refreshId)}/refresh`,{method:'POST',body});closeDialog($('#refresh-dialog'));await poll();notify('媒体链接已更新，任务将继续下载');
  },'refresh-error');});
  async function onTaskAction(button) {
    const task=(snapshot?.tasks||[]).find(t=>String(t.id)===button.dataset.taskId);if(!task)return;
    const action=button.dataset.taskAction;
    if(action==='login'){openDialog('login-dialog',button,task);return;}
    button.closest('.task-more')?.removeAttribute('open');
    if(action==='refresh'){refreshId=task.id;$('#refresh-form').reset();$('#refresh-referer').value=task.referer||'';openDialog('refresh-dialog',button);return;}
    if(action==='delete'&&!confirm(`移除「${task.title || '此课程'}」的任务记录？已下载的本地文件会保留。`))return;
    await withButton(button,async()=>{
      if(action==='copy'){if(!task.output_path)throw new Error('服务未返回文件路径。');if(navigator.clipboard&&window.isSecureContext){await navigator.clipboard.writeText(task.output_path);notify('本地文件路径已复制');}else{prompt('复制文件路径',task.output_path);}return;}
      if(action==='audio'){await api(`/api/tasks/${encodeURIComponent(task.id)}/audio`,{method:'POST',body:{}});await poll();notify('MP3 已加入导出队列，保存到视频所在文件夹');return;}
      if(action==='audio-reveal'){await api(`/api/tasks/${encodeURIComponent(task.id)}/audio-reveal`,{method:'POST',body:{}});notify('已定位 MP3 音频文件');return;}
      if(action==='watch'){await api(`/api/tasks/${encodeURIComponent(task.id)}/watch`,{method:'POST',body:{}});notify('已在默认浏览器打开播放页面');return;}
      if(action==='reveal'){await api(`/api/tasks/${encodeURIComponent(task.id)}/reveal`,{method:'POST',body:{}});notify('已打开文件所在文件夹');return;}
      if(action==='delete')await api(`/api/tasks/${encodeURIComponent(task.id)}`,{method:'DELETE'});
      else await api(`/api/tasks/${encodeURIComponent(task.id)}/${action}`,{method:'POST',body:{}});
      await poll();
      notify({pause:'任务已暂停，下载进度已保留',resume:'任务已加入队列，继续下载',retry:'任务已重新加入下载队列',delete:'任务记录已移除，本地文件已保留'}[action]||'任务已更新');
    });
  }
  async function openOutputFolder(button) {
    await withButton(button, async () => {
      await api('/api/folders/open', {method:'POST',body:{}});
      notify('已打开保存文件夹');
    });
  }
  $('#open-output-folder').addEventListener('click', event => openOutputFolder(event.currentTarget));
  $('#open-setting-folder').addEventListener('click', event => openOutputFolder(event.currentTarget));
  renderTasks();
  void poll();
  pollingTimer=setInterval(()=>{if(!document.hidden)void poll();},2000);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)void poll();});
  window.addEventListener('focus',()=>{void poll();});
  window.addEventListener('pagehide',()=>clearInterval(pollingTimer));
})();
