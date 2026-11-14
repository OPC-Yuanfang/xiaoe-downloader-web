(() => {
  'use strict';
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const paths = {
    archive:'M4 8h16v13H4zM3 3h18v5H3zM9 12h6', download:'M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5',sliders:'M4 7h4m4 0h8M4 17h8m4 0h4M8 4v6m4 4v6m4-6v6',link:'M10 13a5 5 0 0 0 7 .3l3-3a5 5 0 0 0-7-7l-2 2M14 11a5 5 0 0 0-7-.3l-3 3a5 5 0 0 0 7 7l2-2',shield:'M12 3 4 6v6c0 5 8 9 8 9s8-4 8-9V6zM8 12l3 3 5-6',help:'M9.1 9a3 3 0 1 1 5.8 1c-.7 1.3-2.9 1.7-2.9 4M12 17h.01M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0', 'arrow-up-right':'M7 17 17 7M7 7h10v10',home:'M3 10 12 3l9 7M5 9v12h14V9M9 21v-7h6v7','chevron-down':'m6 9 6 6 6-6',plus:'M12 5v14M5 12h14',layers:'m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5',activity:'M2 12h4l3-9 6 18 3-9h4','check-circle':'m8 12 3 3 5-6M22 12a10 10 0 1 1-4-8','hard-drive':'M5 4h14l3 9v6H2v-6zM2 13h20M6 16h.01M10 16h.01','user-check':'M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2M13 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0m3 4 2 2 4-4','external-link':'M15 3h6v6m0-6L11 13M10 3H4v17h17v-7',refresh:'M20 7v5h-5M4 17v-5h5M5.2 7a8 8 0 0 1 13.2-2L20 7M4 17l1.6 2A8 8 0 0 0 19 17',search:'M21 21l-5-5M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0',rotate:'M3 10a9 9 0 1 1 1 7M3 4v6h6',folder:'M3 7V4h6l3 3h9v14H3z',sparkles:'m12 3 2.7 6.3L21 12l-6.3 2.7L12 21l-2.7-6.3L3 12l6.3-2.7z','arrow-right':'M4 12h16m-6-6 6 6-6 6',x:'M6 6l12 12M6 18 18 6',upload:'M12 16V3m-5 5 5-5 5 5M4 16v5h16v-5',info:'M12 11v6m0-10h.01M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0','wifi-off':'m2 2 20 20M8.5 8.5a14 14 0 0 1 12.7 2.3M2.8 10.8a14 14 0 0 1 3-1.9M6 14a9 9 0 0 1 8.9-1.8M10 17a4 4 0 0 1 4 0M12 21h.01',video:'M4 3h11l5 5v13H4zM14 3v6h6M9 12l5 3-5 3z',play:'m8 4 12 8-12 8z',pause:'M7 4h3v16H7zM14 4h3v16h-3z',trash:'M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7',copy:'M8 8h13v13H8zM4 16H2V2h14v2','alert-circle':'M12 7v6m0 4h.01M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0'
  };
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
  function taskButton(task, action, label, name, primary = false) { return `<button class="button${primary ? ' primary' : ''}" data-task-action="${action}" data-task-id="${escape(task.id)}">${icon(name)}${label}</button>`; }
  function renderTask(task) {
    const progress = Math.min(100,Math.max(0,Number(task.progress)||0));
    const status = STATUS[task.status] || task.status || '等待下载';
    const bytes = `${formatBytes(task.downloaded_bytes).text}${task.total_bytes ? ` / ${formatBytes(task.total_bytes).text}` : ''}`;
    const speed = Number(task.speed || task.speed_bytes || 0);
    let actions = '';
    if (ACTIVE.includes(task.status)) actions += taskButton(task,'pause','暂停','pause');
    if (task.status === 'paused') actions += taskButton(task,'resume','继续下载','play',true);
    if (['error','needs_auth'].includes(task.status)) actions += taskButton(task,'retry','重试','refresh',true);
    if (ATTENTION.includes(task.status)) actions += taskButton(task,'refresh','更新链接','link');
    if (task.status === 'completed') actions += taskButton(task,'file','另存文件','download') + taskButton(task,'copy','复制路径','copy');
    if (!ACTIVE.includes(task.status)) actions += `<button class="icon-button" data-task-action="delete" data-task-id="${escape(task.id)}" aria-label="移除任务：${escape(task.title || '未命名课程')}" title="移除记录，保留本地文件">${icon('trash')}</button>`;
    return `<article class="task-row ${escape(task.status)}"><div class="task-row-heading"><div class="task-icon">${icon(task.status === 'completed' ? 'check-circle' : 'video')}</div><div class="task-main"><h3>${escape(task.title || '等待解析课程名称')}</h3><span class="task-url" title="${escape(safeSource(task.url || ''))}">${escape(safeSource(task.url || ''))}</span></div><span class="task-status ${escape(task.status)}">${escape(status)}</span></div><progress class="task-progress" aria-label="${escape(task.title || '课程')}下载进度" max="100" value="${progress.toFixed(2)}">${progress.toFixed(1)}%</progress><div class="task-meta"><span>${escape(bytes)}${speed && task.status === 'downloading' ? ` · ${formatBytes(speed).text}/s` : ''}</span><span>${progress.toFixed(1)}%</span></div>${task.error ? `<p class="task-error">${escape(task.error)}</p>` : ''}<div class="task-actions">${actions}</div></article>`;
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
      $('#task-list').innerHTML = `<div class="empty-state"><div class="empty-illustration">${icon(hasTasks ? 'search' : 'archive')}</div><h3>${hasTasks ? '这里还没有符合条件的任务' : '让你的第一门课程，有处安放'}</h3><p>${hasTasks ? '试试其他筛选条件，或换一个课程关键词。' : '粘贴课程链接或导入 TXT 文件，开始建立自己的课程资料库。'}</p>${hasTasks ? '<button class="button" data-action="clear-filter">查看全部任务</button>' : `<button class="button" data-open="import-dialog">${icon('plus')}添加课程链接</button>`}</div>`;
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
    const browserOpen = auth.opened || ['ready','resolving'].includes(auth.state);
    $('#auth-heading').textContent = browserOpen ? '课程浏览器已打开，可在官方页面完成登录' : '先登录，再开始你的课程归档';
    $('#auth-description').textContent = browserOpen ? '如已完成登录，可批量添加课程链接。页面打开状态并不代表账号已通过验证。' : auth.state === 'unavailable' ? '当前服务未启用浏览器捕获。可安装浏览器依赖后登录，或手动导入已授权的媒体链接。' : '打开课程官方页面，使用微信或手动登录，保留你已有的课程访问权限。';
    $('#auth-button-label').textContent = browserOpen ? '打开课程页面' : '登录课程账号';
    $('#login-status').textContent = auth.message || '';
    renderTasks();
  }
  function setConnected(value, error = '') {
    connected = value;
    $('#connection-pill').classList.toggle('online',value);
    $('#connection-pill').classList.toggle('offline',!value);
    $('#connection-label').textContent = value ? '下载服务已连接' : '下载服务未连接';
    $('#connection-alert').hidden = value;
    if (error) $('#connection-error').textContent = error;
  }
  async function poll() {
    if (pollBusy) return;
    pollBusy = true;
    try { snapshot = await api('/api/state',{timeout:6500}); setConnected(true); renderState(); }
    catch (error) { setConnected(false,error.message); if (!initialized) renderTasks(); }
    finally { initialized = true; pollBusy = false; }
  }
  function openDialog(id, trigger) {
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
    if (id === 'login-dialog' && !$('#login-url').value) {
      if (lastCourseURL) $('#login-url').value = lastCourseURL;
    }
    if (!dialog.open) dialog.showModal();
  }
  function closeDialog(dialog) { dialog?.close(); }
  $$('dialog').forEach(dialog => {
    dialog.addEventListener('close',()=>{ if (openTrigger?.isConnected) openTrigger.focus({preventScroll:true}); });
    dialog.addEventListener('click',e=>{ if (e.target === dialog) {const r = dialog.getBoundingClientRect();if(e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) closeDialog(dialog);} });
  });
  document.addEventListener('click',e=>{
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
  $('#login-form').addEventListener('submit',e=>{e.preventDefault();withButton(e.submitter,async()=>{
    const result=await api('/api/auth/open',{method:'POST',body:{url:$('#login-url').value.trim()},timeout:30000});
    $('#login-status').textContent=result.message || '课程窗口已打开，请在官方页面完成登录并播放课程。';
    notify('已请求打开课程页面，请在下载设备上完成登录');await poll();
  },'login-error');});
  $('#refresh-form').addEventListener('submit',e=>{e.preventDefault();withButton(e.submitter,async()=>{
    if(!refreshId)throw new Error('请选择需要更新链接的任务。');
    const body={media_url:$('#refresh-url').value.trim(),segment_reference:$('#refresh-segment').value.trim()};const referer=$('#refresh-referer').value.trim();if(referer)body.referer=referer;
    await api(`/api/tasks/${encodeURIComponent(refreshId)}/refresh`,{method:'POST',body});closeDialog($('#refresh-dialog'));await poll();notify('媒体链接已更新，任务将继续下载');
  },'refresh-error');});
  async function saveTaskFile(task) {
    let handle;
    const filename = (task.output_path || `${task.title || '课程'}.mp4`).split(/[\\/]/).pop();
    if(!connection.token){
      const link=document.createElement('a');link.href=apiURL(`/api/tasks/${encodeURIComponent(task.id)}/file`);link.download=filename;document.body.appendChild(link);link.click();link.remove();notify('已交给浏览器保存文件');return;
    }
    if(window.showSaveFilePicker){try{handle=await window.showSaveFilePicker({suggestedName:filename,types:[{description:'MP4 视频',accept:{'video/mp4':['.mp4']}}]});}catch(error){if(error.name==='AbortError')return;throw error;}}
    const response=await fetch(apiURL(`/api/tasks/${encodeURIComponent(task.id)}/file`),{headers:connection.token?{'X-API-Token':connection.token}:{},credentials:'omit'});
    if(!response.ok){let data;try{data=await response.json();}catch(_){}throw new Error(data?.error||'无法读取已完成的文件。');}
    if(handle){const writable=await handle.createWritable();try{await response.body.pipeTo(writable);}catch(error){await writable.abort().catch(()=>{});throw error;}notify('文件已保存到所选位置');}
    else{const size=Number(response.headers.get('Content-Length'));if(!size||size>128*1024*1024){await response.body?.cancel();throw new Error(`当前浏览器不支持流式另存大文件。文件已保存在下载设备：${task.output_path || '请查看存储目录'}，可复制路径取用，或使用 Chrome / Edge 的另存文件功能。`);}const blob=await response.blob();const href=URL.createObjectURL(blob);const link=document.createElement('a');link.href=href;link.download=filename;document.body.appendChild(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(href),60000);notify('已交给浏览器保存文件');}
  }
  async function onTaskAction(button) {
    const task=(snapshot?.tasks||[]).find(t=>String(t.id)===button.dataset.taskId);if(!task)return;
    const action=button.dataset.taskAction;
    if(action==='refresh'){refreshId=task.id;$('#refresh-form').reset();$('#refresh-referer').value=task.referer||'';openDialog('refresh-dialog',button);return;}
    if(action==='delete'&&!confirm(`移除「${task.title || '此课程'}」的任务记录？已下载的本地文件会保留。`))return;
    await withButton(button,async()=>{
      if(action==='copy'){if(!task.output_path)throw new Error('服务未返回文件路径。');if(navigator.clipboard&&window.isSecureContext){await navigator.clipboard.writeText(task.output_path);notify('本地文件路径已复制');}else{prompt('复制文件路径',task.output_path);}return;}
      if(action==='file'){await saveTaskFile(task);return;}
      if(action==='delete')await api(`/api/tasks/${encodeURIComponent(task.id)}`,{method:'DELETE'});
      else await api(`/api/tasks/${encodeURIComponent(task.id)}/${action}`,{method:'POST',body:{}});
      await poll();
      notify({pause:'任务已暂停，下载进度已保留',resume:'任务已加入队列，继续下载',retry:'任务已重新加入下载队列',delete:'任务记录已移除，本地文件已保留'}[action]||'任务已更新');
    });
  }
  renderTasks();
  void poll();
  pollingTimer=setInterval(()=>{if(!document.hidden)void poll();},2000);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)void poll();});
  window.addEventListener('pagehide',()=>clearInterval(pollingTimer));
})();
