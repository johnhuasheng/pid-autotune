/* PID-AutoTune 前端：所有曲线、指标、状态都来自后端计算结果，前端不推演、不伪造。 */
'use strict';
const $ = s => document.querySelector(s);
const $$ = s => Array.from(document.querySelectorAll(s));
const fmt = v => window.fmtNum(v);
const pct = v => (v === null || v === undefined || !isFinite(v)) ? '—' : (v * 100).toFixed(v < 0.1 ? 2 : 1) + '%';
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const clone = o => JSON.parse(JSON.stringify(o));

const S = {
  caps: null, templates: [], scenarios: [], case: null, gains: [1, 0, 0], inner: null,
  locks: { kp: false, ki: false, kd: false }, innerLocks: { kp: false, ki: false, kd: false },
  last: null, ghost: null, job: null, jobSince: 0, history: [], projectId: 'default', projects: [],
};
const NAMES = ['kp', 'ki', 'kd'];
const CATEGORY = { competition: '竞赛赛题', engineering: '工程/生活', teaching: '教学科研', benchmark: '独立基准', identified: 'CSV 辨识' };
const CONCL = {
  TARGET_MET: ['达标', 'ok'], BUDGET_EXHAUSTED: ['预算用尽（保留最佳可行解）', 'warn'], TIME_LIMIT: ['到达时间上限', 'warn'],
  CONVERGED: ['局部收敛', 'ok'], NO_FEASIBLE_FOUND: ['未找到可行参数', 'err'], MODEL_INFEASIBLE: ['模型证明目标不可达', 'err'], CANCELLED: ['已取消', 'muted'],
};
const SRC = { simulation: ['仿真', ''], virtual_device: ['虚拟设备（仿真数据）', 'warn'], host_c_firmware: ['主机版固件（同一份 C 代码，模型代替硬件）', 'warn'], serial_device: ['串口设备（实测）', 'ok'], serial_device_readonly: ['串口只读监视（实测）', 'ok'], virtual_device_readonly: ['虚拟设备只读监视', 'warn'], csv_offline: ['CSV 离线', 'muted'] };

async function api(path, body) {
  const opt = body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
  const r = await fetch(path, opt);
  let data; try { data = await r.json(); } catch { throw new Error('服务无响应或返回格式错误'); }
  if (!r.ok) throw new Error(data.error || ('HTTP ' + r.status));
  return data;
}
function toast(msg, err) {
  const d = document.createElement('div'); d.className = 't' + (err ? ' err' : ''); d.textContent = msg; $('#toast').appendChild(d);
  setTimeout(() => d.remove(), err ? 7000 : 3200);
}
function guard(fn) { return async (...a) => { try { await fn(...a); } catch (e) { console.error(e); toast(e.message, true); } }; }
function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }
function badge(text, cls) { return `<span class="badge ${cls || ''}">${esc(text)}</span>`; }
function srcBadge(src) { const s = SRC[src] || [src || '未知', 'muted']; return badge(s[0], s[1]); }
function unitY() { return (S.case && S.case.units && S.case.units.y) || ''; }
function unitU() { return (S.case && S.case.units && S.case.units.u) || ''; }

// ------------------------------------------------------------------ 图表
const charts = {};
function chart(id, opts) { if (!charts[id]) charts[id] = new LineChart($('#' + id), opts); return charts[id]; }

// ------------------------------------------------------------------ 初始化
async function init() {
  const theme = localStorage.getItem('pidtune.theme'); if (theme) document.documentElement.dataset.theme = theme;
  try {
    S.caps = await api('/api/capabilities');
    $('#serverState').textContent = '本地服务 v' + S.caps.version; $('#serverState').className = 'badge ok';
  } catch (e) { $('#serverState').textContent = '服务未连接'; $('#serverState').className = 'badge err'; toast('无法连接本地服务：' + e.message, true); return; }
  [S.templates, S.scenarios, S.projects] = await Promise.all([api('/api/templates'), api('/api/scenarios'), api('/api/projects')]);
  renderProjects(); renderLibrary(); renderSupport(); renderAiStatic(); fillObjectives(); renderConstraintForms();
  bindStatic();
  const saved = loadLocal();
  if (saved && saved.case) { applyState(saved); renderAll(); runTrial(); }
  else await loadTemplate('C17B', true);
  const tab = localStorage.getItem('pidtune.tab'); if (tab) showTab(tab);
  aiLoad();
}

function loadLocal() {
  try { return JSON.parse(localStorage.getItem('pidtune.state.' + S.projectId) || 'null'); } catch { return null; }
}
function applyState(st) {
  S.case = st.case; S.gains = st.gains || S.case.baseline_gains; S.inner = st.inner || null;
  S.locks = st.locks || S.locks; S.innerLocks = st.innerLocks || S.innerLocks;
}
const persist = debounce(() => {
  const st = { case: S.case, gains: S.gains, inner: S.inner, locks: S.locks, innerLocks: S.innerLocks };
  try { localStorage.setItem('pidtune.state.' + S.projectId, JSON.stringify(st)); } catch { }
  api('/api/project', { project: { id: S.projectId, state: st } }).catch(() => { });
}, 800);

function renderProjects() {
  const sel = $('#projectSel');
  sel.innerHTML = S.projects.map(p => `<option value="${esc(p.id)}">${esc(p.name || p.id)}</option>`).join('');
  sel.value = S.projectId;
}

function bindStatic() {
  $$('#tabs button').forEach(b => b.onclick = () => showTab(b.dataset.tab));
  $('#themeBtn').onclick = () => {
    const cur = document.documentElement.dataset.theme || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
    const nx = cur === 'dark' ? 'light' : 'dark'; document.documentElement.dataset.theme = nx; localStorage.setItem('pidtune.theme', nx);
  };
  $('#shutdownBtn').onclick = guard(async () => {
    if (!confirm('关闭本地服务？正在运行的整定任务会被取消。')) return;
    await api('/api/shutdown', {}); $('#serverState').textContent = '服务已关闭'; $('#serverState').className = 'badge err';
    toast('服务已关闭，可以关闭此页面');
  });
  $('#projectSel').onchange = () => {
    S.projectId = $('#projectSel').value;
    const p = S.projects.find(x => x.id === S.projectId);
    const st = loadLocal() || (p && p.state);
    if (st && st.case) { applyState(st); renderAll(); runTrial(); }
    refreshRecords();
  };
  $('#newProjectBtn').onclick = guard(async () => {
    const name = prompt('新项目名称'); if (!name) return;
    const p = await api('/api/project', { project: { name, state: null } });
    S.projects = await api('/api/projects'); S.projectId = p.id; renderProjects(); persist(); toast('已创建项目：' + name);
  });
  $('#runBtn').onclick = guard(() => runTrial());
  $('#resetGainsBtn').onclick = () => { S.gains = clone(S.case.baseline_gains); if (S.case.cascade) S.inner = innerFromCase(); renderGains(); runTrialSoon(); };
  $('#seed').onchange = () => runTrialSoon();
  $('#showMeas').onchange = () => S.last && renderTrial(S.last, true);
  $('#applyJsonBtn').onclick = applyJson;
  $('#tuneBtn').onclick = guard(startTune);
  $('#cancelBtn').onclick = guard(async () => { if (S.job) { await api('/api/job/cancel', { id: S.job }); toast('已请求停止；本地内核会在当前实验后停止，不再下发新参数'); } });
  $('#libSearch').oninput = renderLibrary;
  $$('#libFilter button').forEach(b => b.onclick = () => { $$('#libFilter button').forEach(x => x.classList.remove('on')); b.classList.add('on'); renderLibrary(); });
  $('#robustBtn').onclick = guard(runRobust);
  $('#relayBtn').onclick = guard(() => runIdent('relay'));
  $('#stepBtn').onclick = guard(() => runIdent('step'));
  $('#csvFile').onchange = e => { const f = e.target.files[0]; if (!f) return; const rd = new FileReader(); rd.onload = () => { $('#csvText').value = rd.result; csvHeader(); }; rd.readAsText(f, 'utf-8'); };
  $('#csvText').oninput = debounce(csvHeader, 400);
  $('#csvDemoBtn').onclick = csvDemo;
  $('#csvBtn').onclick = guard(runCsv);
  $('#devRefresh').onclick = guard(devStatus);
  $('#devConnect').onclick = guard(devConnect);
  $('#devDisconnect').onclick = guard(async () => { await api('/api/device/disconnect', {}); devStatus(); });
  $('#devTrialBtn').onclick = guard(devTrial);
  $('#devTuneBtn').onclick = guard(devTune);
  $('#devSelfTest').onclick = guard(devSelfTest);
  $('#devIdentBtn').onclick = guard(devIdentify);
  $('#apBtn').onclick = guard(devAutopilot);
  $('#apCancel').onclick = guard(async () => { if (S.apJob) await api('/api/job/cancel', { id: S.apJob }); });
  $('#monPresetJX').onclick = () => {
    $('#devKind').value = 'serial'; $('#devBaud').value = 9600; $('#monFmt').value = 'numeric';
    $('#monSp').value = 1; $('#monY').value = 2; $('#monU').value = 3; $('#monPeriod').value = '';
    toast('已填入：江协套件原固件格式（第1列目标、第2列实际、第3列输出；第4列随工程不同为积分或微分项）。只读，不会发送任何命令');
  };
  $('#devMonitor').onclick = guard(devMonitor);
  $('#devLogBtn').onclick = guard(devLog);
  $('#safeFromCase').onclick = () => { const sl = S.case.state_limits || []; if (sl.length === 2 && Math.abs(sl[0]) < 1e5 && Math.abs(sl[1]) < 1e5) { $('#safeMin').value = sl[0]; $('#safeMax').value = sl[1]; } else toast('模板没有有限的安全范围，请手动填写', true); };
  $('#codeKind').onchange = guard(renderCode);
  $('#copyCode').onclick = () => { navigator.clipboard.writeText($('#codeOut').textContent); toast('已复制'); };
  $('#recRefresh').onclick = guard(refreshRecords);
  $('#recKind').onchange = guard(refreshRecords);
  $('#recCompare').onclick = guard(compareSelected);
  $('#copyPrompt').onclick = () => { navigator.clipboard.writeText($('#aiPrompt').textContent); toast('已复制提示词'); };
  $('#aiSave').onclick = guard(aiSave);
  $('#aiClear').onclick = guard(async () => { await api('/api/ai/settings', { clear_key: true }); aiLoad(); });
  $('#aiSuggest').onclick = guard(aiSuggest);
}

function showTab(t) {
  $$('#tabs button').forEach(b => b.classList.toggle('active', b.dataset.tab === t));
  $$('.tab').forEach(s => s.classList.toggle('active', s.id === 'tab-' + t));
  localStorage.setItem('pidtune.tab', t);
  if (t === 'records') refreshRecords();
  if (t === 'code') guard(renderCode)();
  if (t === 'device') guard(devStatus)();
  if (t === 'ai') renderAiStatic();
  setTimeout(() => Object.values(charts).forEach(c => c.draw()), 30);
}

// ------------------------------------------------------------------ 模板库
function renderLibrary() {
  const q = ($('#libSearch').value || '').trim().toLowerCase();
  const f = ($('#libFilter .on') || {}).dataset?.f || 'all';
  const order = { competition: 0, engineering: 1, teaching: 2, identified: 3, benchmark: 4 };
  const list = S.templates.filter(t => (f === 'all' || t.category === f || (f === 'kit' && t.kit)) &&
    (!q || JSON.stringify(t).toLowerCase().includes(q))).sort((a, b) => (order[a.category] ?? 9) - (order[b.category] ?? 9));
  $('#libGrid').innerHTML = list.map(t => `
    <div class="card">
      <h4>${esc(t.name)}</h4>
      <div class="meta">${t.kit ? badge('课程 ' + t.kit.lesson, 'ok') : ''}${badge(CATEGORY[t.category] || t.category)} ${badge(t.plant_kind, 'muted')} ${t.cascade ? badge('串级', 'warn') : ''} ${t.has_task ? badge('含赛题判据', 'ok') : ''}</div>
      ${t.competition ? `<div class="req"><b>${t.competition.year} ${esc(t.competition.code)} 题</b> ${esc(t.competition.title)}：${esc(t.competition.requirement)}</div>` : ''}
      <p>${esc(t.description || '')}</p>
      <div class="small-text">${esc(t.status)}</div>
      <div><button class="primary small" data-load="${esc(t.id)}">载入工作台</button> <span class="small-text">${esc(t.id)}</span></div>
    </div>`).join('') || '<p class="desc">没有匹配的模板</p>';
  $$('#libGrid [data-load]').forEach(b => b.onclick = guard(async () => { await loadTemplate(b.dataset.load); showTab('bench'); }));
  $('#scTable').innerHTML = '<tr><th>编号</th><th>领域</th><th>场景</th><th>控制量</th><th>难点</th><th>实现状态</th><th>仿真模板</th></tr>' +
    S.scenarios.map(s => `<tr><td>${esc(s.id)}</td><td>${esc(s.domain)}</td><td>${esc(s.name)}</td><td>${esc(s.controlled_variable)}</td><td>${esc(s.challenges)}</td>
      <td>${s.templates.length ? badge('有仿真模板', 'ok') : badge('规划/待建模', 'muted')}</td>
      <td>${s.templates.map(id => `<a href="#" data-tl="${esc(id)}">${esc(id)}</a>`).join(' ')}</td></tr>`).join('');
  $$('#scTable [data-tl]').forEach(a => a.onclick = guard(async e => { e.preventDefault(); await loadTemplate(a.dataset.tl); showTab('bench'); }));
}

async function loadTemplate(id, silent) {
  const c = await api('/api/template?id=' + encodeURIComponent(id));
  S.case = c; S.gains = clone(c.baseline_gains); S.inner = c.cascade ? innerFromCase() : null;
  S.locks = { kp: false, ki: false, kd: false }; S.innerLocks = { kp: false, ki: false, kd: false }; S.ghost = null;
  $('#objective').value = c.task ? 'task' : (c.recommended_objective || 'balanced');
  renderAll(); await runTrial(); persist();
  if (!silent) toast('已载入：' + c.name);
}
function innerFromCase() { const i = S.case.cascade.inner; return [i.kp || 0, i.ki || 0, i.kd || 0]; }

// ------------------------------------------------------------------ 配置表单
function getPath(o, p) { return p.split('.').reduce((a, k) => a == null ? undefined : a[k], o); }
function setPath(o, p, v) {
  const ks = p.split('.'); let a = o;
  for (let i = 0; i < ks.length - 1; i++) { if (a[ks[i]] == null) a[ks[i]] = /^\d+$/.test(ks[i + 1]) ? [] : {}; a = a[ks[i]]; }
  if (v === undefined) delete a[ks[ks.length - 1]]; else a[ks[ks.length - 1]] = v;
}
function field(label, path, type, opts) {
  opts = opts || {};
  let v = getPath(S.case, path); if (v === undefined) v = opts.def;
  const full = opts.full ? ' class="full"' : '';
  if (type === 'select') {
    return `<label${full}>${esc(label)}<select data-path="${path}" data-type="${opts.num ? 'num' : 'str'}">${opts.options.map(([val, txt]) =>
      `<option value="${esc(val)}" ${String(val) === String(v) ? 'selected' : ''}>${esc(txt)}</option>`).join('')}</select></label>`;
  }
  return `<label${full}>${esc(label)}<input data-path="${path}" data-type="${type}" ${type === 'num' ? 'type="number" step="any"' : ''} value="${v === undefined || v === null ? '' : esc(v)}" placeholder="${esc(opts.ph || '')}"></label>`;
}
function renderAll() {
  const c = S.case;
  $('#caseTitle').textContent = c.name || c.id; $('#caseStatus').textContent = c.status || ''; $('#caseDesc').textContent = c.description || '';
  const kinds = S.caps.plant_kinds, kind = c.plant.kind, spec = kinds[kind];
  let h = field('对象类型', 'plant.kind', 'select', { full: true, options: Object.entries(kinds).map(([k, v]) => [k, v.label]) });
  h += `<div class="full small-text">${esc(spec.equation)}</div>`;
  for (const p of spec.params) {
    const isStr = typeof p.default === 'string';
    h += field(`${p.label}${p.unit ? '（' + p.unit + '）' : ''}`, 'plant.' + p.key, isStr ? 'str' : 'num', { def: p.default, full: p.key === 'expr' });
  }
  $('#plantForm').innerHTML = h;
  const outs = spec.outputs.map(o => [o, o]);
  $('#expForm').innerHTML = [
    field('采样周期 dt（s）', 'dt', 'num'), field('实验时长（s）', 'duration_s', 'num'),
    field('目标切换时刻（s）', 'step_time', 'num'), field('初值', 'initial_y', 'num'),
    field('目标值', 'target', 'num'), field('测量噪声标准差', 'measurement_noise_std', 'num', { def: 0 }),
    field('安全下限（越界中止）', 'state_limits.0', 'num'), field('安全上限', 'state_limits.1', 'num'),
    field('误差带（幅值比例）', 'settling_band_fraction', 'num', { def: 0.02 }), field('最短保持（s）', 'minimum_hold_s', 'num', { def: 0.5 }),
    field('被控信号', 'signal', 'select', { options: [['', '默认：' + spec.outputs[0]], ...outs], def: '' }),
    field('输入初值 u_initial', 'u_initial', 'num', { ph: '默认=偏置' }),
    field('测量单位', 'units.y', 'str'), field('输出单位', 'units.u', 'str'),
  ].join('');
  $('#ctlForm').innerHTML = [
    field('结构', 'controller.mode', 'select', { def: 'PID', options: [['P', 'P'], ['PI', 'PI'], ['PD', 'PD'], ['PID', 'PID']] }),
    field('控制方向', 'direction', 'select', { num: true, def: 1, options: [[1, '+1 正作用'], [-1, '-1 反作用']] }),
    field(c.cascade ? '外环输出下限（=内环设定下限）' : '输出下限', 'output_limits.0', 'num'),
    field(c.cascade ? '外环输出上限' : '输出上限', 'output_limits.1', 'num'),
    field('输出偏置 bias', 'bias', 'num', { def: 0 }), field('微分滤波 τ（s）', 'derivative_filter_tau_s', 'num', { def: 0.02 }),
    field('微分位置', 'controller.derivative_on', 'select', { def: 'measurement', options: [['measurement', '测量侧（无冲击）'], ['error', '误差侧']] }),
    field('抗积分饱和', 'controller.anti_windup', 'select', { def: 'conditional', options: [['conditional', '条件积分'], ['back_calculation', '反算法'], ['clamp', '积分限幅'], ['none', '无（对比用）']] }),
    field('积分限幅（输出单位）', 'controller.integral_limit', 'num', { ph: 'clamp 模式用' }),
    field('输出变化率限制（/s）', 'controller.rate_limit', 'num', { ph: '留空=不限' }),
    field('设定值权重 b', 'controller.setpoint_weight', 'num', { def: 1 }), field('误差死区', 'controller.error_deadband', 'num', { def: 0 }),
    field('算法形式', 'controller.form', 'select', { def: 'positional', options: [['positional', '位置式'], ['incremental', '增量式（课程03/05）']] }),
    field('死区内处理', 'controller.deadband_zero_output', 'select', { num: true, def: 0, options: [[0, '误差视为0（积分保持）'], [1, '直接输出0不积分（课程11）']] }),
    field('积分分离阈值 |e|', 'controller.integral_separation', 'num', { ph: '留空=不用（课程07）' }),
    field('变速积分系数 k', 'controller.variable_integral_k', 'num', { ph: 'C=1/(k|e|+1)（课程08）' }),
    field('误差积分上限 ∫e·dt', 'controller.integral_state_limit', 'num', { ph: '留空=不限（课程06）' }),
    field('输出偏移（静摩擦补偿）', 'controller.output_offset', 'num', { def: 0, ph: '课程11' }),
  ].join('');
  $('#cascadeBox').hidden = !c.cascade;
  if (c.cascade) {
    $('#cascadeBox').open = true;
    $('#innerForm').innerHTML = [
      field('内环测量信号', 'cascade.inner_signal', 'select', { options: outs }),
      field('外环每 N 个内环周期运行一次', 'cascade.outer_every', 'num'),
      field('内环结构', 'cascade.inner.mode', 'select', { options: [['P', 'P'], ['PI', 'PI'], ['PD', 'PD'], ['PID', 'PID']] }),
      field('内环方向', 'cascade.inner.direction', 'select', { num: true, options: [[1, '+1'], [-1, '-1']] }),
      field('执行器下限', 'cascade.inner.output_limits.0', 'num'), field('执行器上限', 'cascade.inner.output_limits.1', 'num'),
      field('内环微分滤波 τ', 'cascade.inner.derivative_filter_tau', 'num', { def: 0.02 }),
      field('内环测试：阶跃目标', 'cascade.inner_test.target', 'num'),
    ].join('');
  }
  $$('#cfgPanel [data-path]').forEach(el => el.onchange = onFieldChange);
  $('#jsProfile').value = c.setpoint_profile ? JSON.stringify(c.setpoint_profile) : '';
  $('#jsDist').value = c.disturbances ? JSON.stringify(c.disturbances) : (c.disturbance ? JSON.stringify([{ t: c.disturbance.at_s, value: c.disturbance.value }]) : '');
  $('#jsEvents').value = c.plant_events ? JSON.stringify(c.plant_events) : '';
  $('#jsSensor').value = c.sensor ? JSON.stringify(c.sensor) : '';
  $('#jsTask').value = c.task ? JSON.stringify(c.task, null, 1) : '';
  renderGains(); validateNow();
}
function onFieldChange(e) {
  const el = e.target, path = el.dataset.path, t = el.dataset.type;
  let v = el.value;
  if (t === 'num') v = v === '' ? undefined : Number(v);
  if (v === '' && path === 'signal') v = undefined;
  if (path === 'plant.kind') {
    const spec = S.caps.plant_kinds[v]; S.case.plant = { kind: v };
    spec.params.forEach(p => S.case.plant[p.key] = p.default);
    delete S.case.signal; delete S.case.initial_state;
    S.case.status = '用户自定义（仅仿真）';
    if (S.case.cascade) { delete S.case.cascade; S.inner = null; }
  } else {
    if (t === 'num' && v !== undefined && !isFinite(v)) { toast('请输入数值', true); return; }
    setPath(S.case, path, v);
    if (path === 'step_time' || path === 'target' || path === 'initial_y') { if (S.case.setpoint_profile && path !== 'initial_y') toast('注意：已设置目标剖面，单次阶跃参数被剖面覆盖'); }
  }
  if (path === 'cascade.inner.mode' || path === 'controller.mode') renderGains();
  if (path === 'plant.kind') renderAll();
  validateNow(); runTrialSoon(); persist();
}
function applyJson() {
  const pairs = [['#jsProfile', 'setpoint_profile'], ['#jsDist', 'disturbances'], ['#jsEvents', 'plant_events'], ['#jsSensor', 'sensor'], ['#jsTask', 'task']];
  try {
    for (const [sel, key] of pairs) {
      const t = $(sel).value.trim();
      if (!t) { delete S.case[key]; if (key === 'disturbances') delete S.case.disturbance; continue; }
      S.case[key] = JSON.parse(t);
      if (key === 'disturbances') delete S.case.disturbance;
    }
  } catch (e) { toast('JSON 格式错误：' + e.message, true); return; }
  validateNow(); runTrialSoon(); persist(); toast('已应用');
}
const validateNow = debounce(guard(async () => {
  const v = await api('/api/validate', { case: S.case });
  $('#validateBox').innerHTML = v.errors.map(e => `<div class="m err">✖ ${esc(e)}</div>`).join('') + v.warnings.map(e => `<div class="m warn">⚠ ${esc(e)}</div>`).join('');
}), 150);

// ------------------------------------------------------------------ 增益
function gainRows(prefix, gains, locks, mode, title) {
  return `<div class="small-text" style="margin-top:6px">${title}</div>` + NAMES.map((n, i) => {
    const on = n === 'kp' || (n === 'ki' && mode.includes('I')) || (n === 'kd' && mode.includes('D'));
    const v = gains[i] || 0, lv = v > 0 ? Math.log10(v) : -3;
    const lo = Math.floor(lv) - 2, hi = Math.ceil(lv) + 2;
    return `<div class="gain ${on ? '' : 'disabled'}" title="${on ? '' : '当前结构不含此项（值固定为 0，不参与搜索）'}">
      <b>${['Kp', 'Ki', 'Kd'][i]}</b>
      <input type="range" min="${lo}" max="${hi}" step="0.01" value="${v > 0 ? lv : lo}" data-g="${prefix}${i}" ${on ? '' : 'disabled'}>
      <input type="number" step="any" min="0" value="${on ? +(+v).toPrecision(6) : 0}" data-gn="${prefix}${i}" ${on ? '' : 'disabled'}>
      <span class="lock ${locks[n] ? 'on' : ''}" data-lock="${prefix}${n}" title="锁定：自动整定时保持不变">${locks[n] ? '🔒' : '🔓'}</span></div>`;
  }).join('');
}
function renderGains() {
  const mode = ((S.case.controller || {}).mode || 'PID').toUpperCase();
  let h = gainRows('o', S.gains, S.locks, mode, S.case.cascade ? '外环（' + (S.case.signal || '主输出') + '）' : `结构 ${mode}；增益为非负幅值，方向 ${S.case.direction === -1 ? '-1' : '+1'}`);
  if (S.case.cascade) {
    const im = (S.case.cascade.inner.mode || 'PI').toUpperCase();
    h += gainRows('i', S.inner, S.innerLocks, im, `内环（${S.case.cascade.inner_signal}）`);
    h += `<div class="row"><button class="small" id="innerTestBtn">只测内环（外环断开）</button></div>`;
  }
  if (S.case.kit) h += kitLine();
  $('#gainBox').innerHTML = h;
  $('#loopLabel').textContent = S.case.cascade ? '串级：先内环后外环' : '';
  const arr = p => p === 'o' ? S.gains : S.inner;
  $$('#gainBox [data-g]').forEach(el => el.oninput = () => {
    const p = el.dataset.g[0], i = +el.dataset.g[1];
    const v = +el.value <= +el.min ? 0 : Math.pow(10, +el.value);
    arr(p)[i] = +v.toPrecision(5);
    $(`#gainBox [data-gn="${p}${i}"]`).value = arr(p)[i];
    const kl = $('#gainBox .kitline'); if (kl) kl.outerHTML = kitLine();
    runTrialSoon(); persist();
  });
  $$('#gainBox [data-gn]').forEach(el => el.onchange = () => {
    const p = el.dataset.gn[0], i = +el.dataset.gn[1], v = Number(el.value);
    if (!isFinite(v) || v < 0) { toast('增益必须是非负有限数（方向请用 direction）', true); el.value = arr(p)[i]; return; }
    arr(p)[i] = v; renderGains(); runTrialSoon(); persist();
  });
  $$('#gainBox [data-lock]').forEach(el => el.onclick = () => {
    const p = el.dataset.lock[0], n = el.dataset.lock.slice(1), L = p === 'o' ? S.locks : S.innerLocks;
    L[n] = !L[n]; renderGains(); persist();
  });
  if ($('#innerTestBtn')) $('#innerTestBtn').onclick = guard(() => runTrial('inner'));
}
function kitLine() {
  /* 本软件并联连续增益 → 课程代码写法（Ki×T、Kd/T）与旋钮位置（RP = 值/满量程×4095） */
  const k = S.case.kit, T = S.case.dt, full = k.knob_full_scale || 2;
  const conv = (g, m) => { const c = currentGains(m, g); return [c[0], c[1] * T, c[2] / T]; };
  const knob = v => v > full ? `<span style="color:var(--err)">超出旋钮0~${full}</span>` : `${(v / full * 100).toFixed(1)}%`;
  const row = (title, g, m) => { const [p, i, d] = conv(g, m); return `${title}<b>Kp=${fmt(p)} Ki=${fmt(i)} Kd=${fmt(d)}</b>　旋钮 RP1 ${knob(p)} · RP2 ${knob(i)} · RP3 ${knob(d)}`; };
  let h = `<div class="kitline">${esc(k.name)} 课程 ${esc(k.lesson)} 的原工程写法（T=${T}s 预乘）：<br>` + row(S.case.cascade ? '外环 ' : '', S.gains, (S.case.controller || {}).mode);
  if (S.case.cascade) h += '<br>' + row('内环 ', S.inner, S.case.cascade.inner.mode);
  return h + `<br><span class="small-text">对应工程：${esc(k.project_root)}/${esc(k.project)}</span></div>`;
}
function currentGains(mode, g) {
  mode = (mode || 'PID').toUpperCase();
  return [g[0], mode.includes('I') ? g[1] : 0, mode.includes('D') ? g[2] : 0];
}

// ------------------------------------------------------------------ 仿真
const runTrialSoon = debounce(() => { if ($('#autoRun').checked) guard(runTrial)(); }, 250);
async function runTrial(loop) {
  if (!S.case) return;
  const mode = (S.case.controller || {}).mode;
  const body = { case: S.case, gains: currentGains(mode, S.gains), seed: Number($('#seed').value) || 0, project_id: S.projectId };
  if (S.case.cascade) body.inner_gains = currentGains(S.case.cascade.inner.mode, S.inner);
  if (loop === 'inner') body.loop = 'inner';
  $('#runBtn').disabled = true;
  try {
    const r = await api('/api/trial', body);
    if ($('#keepGhost').checked && S.last && S.last.trace && loop !== 'inner') S.ghost = S.last; else S.ghost = null;
    if (loop !== 'inner') S.last = r;
    renderTrial(r);
  } finally { $('#runBtn').disabled = false; }
}
function col(tr, k) { return tr && tr.data ? tr.data[k] : null; }
function renderTrial(r, keepGhost) {
  const tr = r.trace, t = col(tr, 'timestamp_s');
  const ser = [];
  if (S.ghost && S.ghost.trace && r.template_id === S.ghost.template_id && r !== S.ghost) {
    ser.push({ x: col(S.ghost.trace, 'timestamp_s'), y: col(S.ghost.trace, 'plant_y_true'), color: '--ghost', label: '上次', width: 1.3, dash: [4, 3] });
  }
  if ($('#showMeas').checked) ser.push({ x: t, y: col(tr, 'measurement_y'), color: '--c5', label: '测量值', width: 1, alpha: .6 });
  ser.push({ x: t, y: col(tr, 'setpoint'), color: '--c2', label: '设定值', step: true, width: 1.4 });
  ser.push({ x: t, y: col(tr, 'plant_y_true'), color: '--c1', label: '被控量', width: 2 });
  if (col(tr, 'inner_measurement')) { /* 内环信息放在下方图 */ }
  chart('chartY', { xLabel: '时间 s', yLabel: unitY() }).set(ser);
  const us = [{ x: t, y: col(tr, 'output_u'), color: '--c3', label: '输出 u', width: 1.4 }];
  const hasInner = !!col(tr, 'inner_setpoint');
  $('#innerChartBox').hidden = !hasInner;
  if (hasInner) chart('chartInner', { yLabel: (S.case.cascade && S.case.cascade.inner_unit) || '' }).set([
    { x: t, y: col(tr, 'inner_setpoint'), color: '--c4', label: '内环设定', step: true, width: 1.3 },
    { x: t, y: col(tr, 'inner_measurement'), color: '--c5', label: '内环测量', width: 1.4 }]);
  const lim = (r.case || S.case).output_limits;
  chart('chartU', { xLabel: '', yLabel: unitU(), hlines: [{ y: lim[0] }, { y: lim[1] }] }).set(us);
  $('#legendMain').innerHTML = ser.map(s => `<span><i style="background:${s.color.startsWith('--') ? `var(${s.color})` : s.color}"></i>${esc(s.label)}</span>`).join('');
  const res = r.result, m = res.metrics || {};
  $('#srcNote').innerHTML = `${srcBadge(r.source)} 实验 ${esc(r.id || '')} · 种子 ${r.seed ?? '—'} · ${res.status === 'completed' ? '完整运行' : badge('中止：' + res.stop_reason, 'err')} · 评价信号：${esc(res.evaluation_signal || '')}${tr.decimated_from ? ` · 显示已抽稀（原 ${tr.decimated_from} 点，含极值）` : ''} · 耗时 ${res.elapsed_s ?? '—'}s`;
  const cards = [
    ['IAE', fmt(m.iae)], ['归一化平均|误差|', pct(m.normalized_mean_abs_error)], ['超调', pct(m.overshoot_fraction)],
    ['调节时间', m.settling_time_s === null || m.settling_time_s === undefined ? '<small>未观察到</small>' : fmt(m.settling_time_s) + '<small> s</small>'],
    ['上升时间 10-90%', m.rise_time_s == null ? '—' : fmt(m.rise_time_s) + '<small> s</small>'],
    ['末段平均|误差|', fmt(m.tail_mean_abs_error) + `<small> ${esc(unitY())}</small>`], ['RMSE', fmt(m.rmse)],
    ['饱和占比', pct(m.saturation_fraction)], ['输出全变差', fmt(m.output_total_variation)], ['ITAE', fmt(m.itae)],
  ];
  if (m.disturbance_recovery_time_s !== undefined) cards.push(['扰动恢复', m.disturbance_recovery_time_s == null ? '<small>未恢复</small>' : fmt(m.disturbance_recovery_time_s) + '<small> s</small>']);
  if (r.margins && r.margins.available) {
    cards.push(['相位裕度', r.margins.phase_margin_deg == null ? '—' : fmt(r.margins.phase_margin_deg) + '<small>°</small>']);
    cards.push(['增益裕度', r.margins.gain_margin_db == null ? '—' : fmt(r.margins.gain_margin_db) + '<small> dB</small>']);
    cards.push(['Ms', fmt(r.margins.max_sensitivity_Ms)]);
  }
  $('#metrics').innerHTML = m.valid === false ? `<p class="desc">${esc(m.reason || '无有效指标')}</p>` :
    cards.map(([k, v]) => `<div class="metric"><div class="k">${k}</div><div class="v">${v}</div></div>`).join('');
  $('#metricNote').textContent = m.normalization ? `幅值 ${fmt(m.normalization.amplitude)}，窗口 ${fmt(m.normalization.window_s)}s，误差带 ±${fmt(m.normalization.band_abs)}` : '';
  $('#diag').innerHTML = (r.diagnosis || []).map(d => `<div class="it ${d.level}"><b>${esc(d.text)}</b><span>${esc(d.suggestion)}</span></div>`).join('');
  const tk = r.task_report;
  $('#taskBox').innerHTML = tk ? `<div class="task"><div class="panel-h"><b>赛题判据：${esc(tk.title || '')}</b>${badge(`${tk.passed}/${tk.total} 通过`, tk.all_passed ? 'ok' : 'err')}</div>
    <div class="small-text">${esc(tk.source || '')}；${esc(tk.disclaimer)}</div>
    ${tk.checks.map(c => `<div class="ck"><span class="s ${c.passed ? 'pass' : 'fail'}">${c.passed ? '✓' : '✗'}</span><span>${esc(c.label)}<br><span class="small-text">${esc(c.detail)}</span></span></div>`).join('')}</div>` : '';
  const segs = m.segments || [];
  $('#segPanel').hidden = segs.length < 2;
  $('#segTable').innerHTML = '<tr><th>类型</th><th>窗口 s</th><th>变化</th><th>IAE</th><th>超调/峰值偏差</th><th>调节/恢复时间</th><th>末段|误差|</th></tr>' + segs.map(s => `<tr>
    <td>${{ setpoint: '设定值变化', disturbance: '扰动', plant_change: '对象参数变化' }[s.type] || s.type}</td>
    <td class="num">${fmt(s.t_start)} – ${fmt(s.t_end)}</td>
    <td class="num">${s.type === 'setpoint' ? fmt(s.from) + ' → ' + fmt(s.to) : (s.changed ? esc(JSON.stringify(s.changed)) : '')}</td>
    <td class="num">${fmt(s.iae)}</td>
    <td class="num">${s.type === 'setpoint' ? pct(s.overshoot_fraction) : fmt(s.peak_deviation)}</td>
    <td class="num">${(s.settling_time_s ?? s.recovery_time_s) == null ? '未观察到' : fmt(s.settling_time_s ?? s.recovery_time_s) + ' s'}</td>
    <td class="num">${fmt(s.tail_mean_abs_error)}</td></tr>`).join('');
}

// ------------------------------------------------------------------ 自动整定
function fillObjectives() {
  $('#objective').innerHTML = Object.entries(S.caps.objectives).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join('');
}
const CONS = [
  ['max_overshoot', '最大超调（0.05=5%）', 'num'], ['max_settling_s', '最长调节时间 s', 'num'], ['max_saturation_fraction', '最大饱和占比', 'num'],
  ['max_tail_abs_error', '末段|误差|上限', 'num'], ['max_disturbance_recovery_s', '扰动恢复上限 s', 'num'],
  ['min_phase_margin_deg', '最小相位裕度 °', 'num'], ['max_Ms', '最大 Ms', 'num'],
  ['require_settled', '必须稳定', 'bool'], ['task_all_pass', '赛题判据全通过', 'bool'],
];
function renderConstraintForms() {
  const mk = pre => CONS.map(([k, l, t]) => t === 'bool' ? `<label class="chk full"><input type="checkbox" id="${pre}_${k}"> ${l}</label>` :
    `<label>${l}<input id="${pre}_${k}" type="number" step="any" placeholder="不限"></label>`).join('');
  $('#consForm').innerHTML = mk('c'); $('#tgtForm').innerHTML = mk('g');
}
function readCons(pre) {
  const o = {};
  for (const [k, , t] of CONS) {
    const el = $(`#${pre}_${k}`);
    if (t === 'bool') { if (el.checked) o[k] = true; } else if (el.value !== '') o[k] = Number(el.value);
  }
  return o;
}
async function startTune() {
  const mode = ((S.case.controller || {}).mode || 'PID').toUpperCase();
  const locks = {}; NAMES.forEach((n, i) => { if (S.locks[n]) locks[n] = currentGains(mode, S.gains)[i]; });
  const req = {
    objective: $('#objective').value, budget: +$('#budget').value, time_limit_s: +$('#timeLimit').value,
    info_mode: $('#infoMode').value, robust_level: $('#robustLevel').value, search_seed: +$('#searchSeed').value,
    stop_on_target: $('#stopOnTarget').checked, mode, locks, initial: currentGains(mode, S.gains),
    constraints: readCons('c'), targets: readCons('g'),
  };
  if (S.case.cascade) {
    const im = (S.case.cascade.inner.mode || 'PI').toUpperCase();
    const il = {}; NAMES.forEach((n, i) => { if (S.innerLocks[n]) il[n] = currentGains(im, S.inner)[i]; });
    Object.assign(req, { loop: 'both', inner_initial: currentGains(im, S.inner), inner_locks: il, inner_mode: im });
  }
  const snap = await api('/api/autotune', { case: S.case, request: req, project_id: S.projectId });
  S.job = snap.id; S.jobSince = 0; S.history = []; S.jobBase = S.last;
  $('#tuneBtn').disabled = true; $('#cancelBtn').disabled = false; $('#tuneResult').innerHTML = '';
  pollJob();
}
async function pollJob() {
  if (!S.job) return;
  let s;
  try { s = await api(`/api/job?id=${S.job}&since=${S.jobSince}`); } catch (e) { toast(e.message, true); return; }
  S.history.push(...s.history); S.jobSince = s.history_len;
  const st = { RUNNING: ['运行中', ''], VALIDATING: ['校验中', ''], CANCELLING: ['停止中', 'warn'], COMPLETED: ['完成', 'ok'], CANCELLED: ['已取消', 'muted'], FAILED: ['失败', 'err'], CREATED: ['已创建', ''] }[s.state] || [s.state, ''];
  $('#jobState').textContent = st[0]; $('#jobState').className = 'badge ' + st[1];
  const loopTxt = s.loop === 'inner' ? '内环' : s.loop === 'outer' ? '外环' : '';
  $('#progBar').style.width = Math.min(100, (S.history.filter(h => h.loop === s.loop).length / (s.budget || 1)) * 100) + '%';
  const b = s.best;
  $('#progText').innerHTML = `${loopTxt} ${esc(s.phase || '')} · 已评估 ${S.history.length} 个候选 · ${s.elapsed_s}s` +
    (b ? `<br>当前最佳可行：[${b.gains.map(fmt).join(', ')}]，J=${fmt(b.J)}${b.task ? `，判据 ${b.task.passed}/${b.task.total}` : ''}` : '<br>尚无可行解');
  const feas = S.history.filter(h => h.feasible && h.J != null);
  let best = Infinity; const bx = [], by = [];
  S.history.forEach((h, i) => { if (h.feasible && h.J < best) best = h.J; bx.push(i + 1); by.push(isFinite(best) ? best : null); });
  const lg = v => v == null || v <= 0 ? null : Math.log10(v);
  chart('chartHist', { xLabel: '候选序号', yLabel: 'log10 J' }).set([
    { x: feas.map(h => S.history.indexOf(h) + 1), y: feas.map(h => lg(h.J)), color: '--ghost', label: '可行候选 log10 J', width: 1 },
    { x: bx, y: by.map(lg), color: '--c1', label: '历史最佳 log10 J', width: 2, step: true }]);
  if (['COMPLETED', 'CANCELLED', 'FAILED'].includes(s.state)) {
    $('#tuneBtn').disabled = false; $('#cancelBtn').disabled = true; S.job = null;
    renderTuneResult(s); return;
  }
  setTimeout(pollJob, 450);
}
function renderTuneResult(s) {
  if (s.state === 'FAILED') { $('#tuneResult').innerHTML = `<div class="box">${badge('失败', 'err')} ${esc(s.error)}</div>`; return; }
  const r = s.result || {}, casc = !!(r.inner || r.outer);
  const main = casc ? (r.outer || r.inner) : r;
  const c = CONCL[r.conclusion] || [r.conclusion, ''];
  let h = `<div class="box"><div class="concl">${badge(c[0], c[1])} ${esc(r.conclusion || '')}</div><div class="small-text">${esc(r.conclusion_text || '')}</div>`;
  if (r.model_infeasible_evidence) h += `<div class="small-text" style="color:var(--err)">${esc(r.model_infeasible_evidence.evidence)}</div>`;
  if (casc) {
    h += `<div class="kv"><span>内环</span><span>${r.inner_gains ? '[' + r.inner_gains.map(fmt).join(', ') + ']' : '—'}（${esc(r.inner?.conclusion || '')}）</span>
      <span>外环</span><span>${r.outer_gains ? '[' + r.outer_gains.map(fmt).join(', ') + ']' : '—'}</span></div>`;
  } else if (main && main.best) {
    const m = main.best.metrics;
    h += `<div class="kv"><span>最佳参数</span><span><b>[${main.best.gains.map(fmt).join(', ')}]</b></span>
      <span>超调 / 调节</span><span>${pct(m.overshoot_fraction)} / ${m.settling_time_s == null ? '未观察到' : fmt(m.settling_time_s) + 's'}</span>
      <span>归一化 IAE</span><span>${pct(m.normalized_mean_abs_error)}</span>
      ${main.improvement ? `<span>相对初值</span><span>目标函数 ${main.improvement.baseline_feasible ? '改善 ' + pct(main.improvement.objective_improvement) : '（初值不满足硬约束）'}；归一化 IAE ${main.improvement.relative_improvement >= 0 ? '降低 ' + pct(main.improvement.relative_improvement) : '升高 ' + pct(-main.improvement.relative_improvement) + '（目标函数还包含超调/噪声敏感度/判据等项）'}<br><span class="small-text">初值 [${main.improvement.baseline_gains.map(fmt).join(', ')}]</span></span>` : ''}
      ${main.best.task ? `<span>赛题判据</span><span>${main.best.task.passed}/${main.best.task.total}</span>` : ''}
      ${main.margins && main.margins.available ? `<span>裕度</span><span>PM ${fmt(main.margins.phase_margin_deg)}°，GM ${fmt(main.margins.gain_margin_db)} dB，Ms ${fmt(main.margins.max_sensitivity_Ms)}</span>` : ''}</div>`;
  }
  if (main) {
    h += `<div class="small-text">评估 ${main.evaluations}/${main.budget}，仿真 ${main.simulations} 次，${main.elapsed_s}s，停止原因 ${esc(main.stop_reason)}，算法 ${esc(main.algorithm)}，种子 ${main.search_seed}</div>`;
    if (main.model_info_used?.length) h += `<div class="small-text">提供给算法的信息：${main.model_info_used.map(esc).join('；')}</div>`;
    if (main.unmet_targets?.length) h += `<div class="small-text" style="color:var(--warn)">未满足的目标：${main.unmet_targets.join('、')}</div>`;
    if (main.validation) {
      const ok = main.validation.filter(v => v.status === 'completed').length;
      h += `<div class="small-text">未参与搜索的验证工况：${ok}/${main.validation.length} 完整运行；最差归一化 IAE ${pct(Math.max(...main.validation.map(v => v.normalized_mean_abs_error ?? 0)))}</div>`;
    }
  }
  h += `<div class="row">${(casc ? r.outer_gains : main && main.best) ? '<button class="primary small" id="applyBest">应用最佳参数</button>' : ''}
    ${s.experiment_id ? `<a class="small-text" href="/api/export?id=${s.experiment_id}&fmt=json">导出整定记录</a>` : ''}</div></div>`;
  $('#tuneResult').innerHTML = h;
  if ($('#applyBest')) $('#applyBest').onclick = guard(async () => {
    if (casc) { S.gains = clone(r.outer_gains); S.inner = clone(r.inner_gains); } else S.gains = clone(main.best.gains);
    renderGains(); await runTrial(); persist(); toast('已应用最佳参数并重新仿真');
  });
}

// ------------------------------------------------------------------ 鲁棒性
async function runRobust() {
  const mode = (S.case.controller || {}).mode;
  const body = { case: S.case, gains: currentGains(mode, S.gains), project_id: S.projectId };
  if (S.case.cascade) body.inner_gains = currentGains(S.case.cascade.inner.mode, S.inner);
  $('#robustBtn').disabled = true;
  try {
    const r = await api('/api/robustness', body);
    $('#robustSummary').innerHTML = `<p class="desc">参数 [${r.gains.map(fmt).join(', ')}]：${r.completed}/${r.total} 个工况完整运行。${esc(r.note)}</p>`;
    $('#robustTable').innerHTML = '<tr><th>工况</th><th>状态</th><th>归一化IAE</th><th>超调</th><th>调节时间</th><th>末段|误差|</th><th>饱和</th></tr>' + r.rows.map(x => `<tr>
      <td>${esc(x.name)}</td><td>${x.status === 'completed' ? badge('完成', 'ok') : badge('中止 ' + (x.stop_reason || ''), 'err')}</td>
      <td class="num">${pct(x.normalized_mean_abs_error)}</td><td class="num">${pct(x.overshoot_fraction)}</td>
      <td class="num">${x.settling_time_s == null ? '未观察到' : fmt(x.settling_time_s)}</td><td class="num">${fmt(x.tail_mean_abs_error)}</td><td class="num">${pct(x.saturation_fraction)}</td></tr>`).join('');
    const mg = r.margins;
    if (mg && mg.available) {
      $('#bodeNote').textContent = `GM ${fmt(mg.gain_margin_db)} dB · PM ${fmt(mg.phase_margin_deg)}° · Ms ${fmt(mg.max_sensitivity_Ms)} · 穿越 ${fmt(mg.crossover_rad_s)} rad/s · ${mg.note}`;
      chart('chartMag', { logX: true, xLabel: 'ω rad/s', yLabel: '|L| dB', hlines: [{ y: 0 }] }).set([{ x: mg.bode.map(b => b.w), y: mg.bode.map(b => b.mag_db), color: '--c1', label: '|L| dB' }]);
      chart('chartPh', { logX: true, xLabel: 'ω rad/s', yLabel: '相位°', hlines: [{ y: -180 }] }).set([{ x: mg.bode.map(b => b.w), y: mg.bode.map(b => b.phase_deg), color: '--c2', label: '相位°' }]);
    } else {
      $('#bodeNote').textContent = mg ? (mg.reason || '不可用') : '串级结构不提供整体裕度';
      chart('chartMag', {}).set([]); chart('chartPh', {}).set([]);
    }
  } finally { $('#robustBtn').disabled = false; }
}

// ------------------------------------------------------------------ 辨识
async function runIdent(method) {
  const mode = ((S.case.controller || {}).mode || 'PID');
  const r = await api('/api/identify', { case: S.case, method, mode, project_id: S.projectId });
  const t = r.trace.data.timestamp_s;
  const ser = [{ x: t, y: r.trace.data.y, color: '--c1', label: '测量 y' }];
  if (r.prediction) ser.push({ x: t.length === r.prediction.data.p.length ? t : t.filter((_, i) => i < r.prediction.data.p.length), y: r.prediction.data.p, color: '--c2', label: '模型拟合', dash: [5, 3] });
  chart('chartId', { xLabel: '时间 s', yLabel: unitY() }).set(ser);
  let h = `<p class="desc">${badge(method === 'relay' ? '继电反馈' : '开环阶跃')} 实验 ${esc(r.id)}：${r.status === 'completed' ? '完成' : badge('中止 ' + r.stop_reason, 'err')}。${esc(r.note)}</p>`;
  if (r.model) h += `<div class="kv">${Object.entries(r.model.params || r.model).filter(([k]) => k !== 'note').map(([k, v]) => `<span>${esc(k)}</span><span>${typeof v === 'number' ? fmt(v) : esc(JSON.stringify(v))}</span>`).join('')}</div>`;
  else h += '<p class="desc">没有得到可用模型（对象不稳定、振荡不足或越界）。可改用黑箱自动整定。</p>';
  h += '<div class="table-wrap"><table class="table"><tr><th>规则</th><th>结构</th><th>Kp</th><th>Ki</th><th>Kd</th><th>说明</th><th></th></tr>' + r.rules.map((x, i) => `<tr>
    <td>${esc(x.rule)}</td><td>${esc(x.structure)}</td>${x.gains.map(g => `<td class="num">${fmt(g)}</td>`).join('')}<td class="small-text">${esc(x.note || '')}</td>
    <td><button class="small" data-try="${i}">试用</button></td></tr>`).join('') + '</table></div>';
  $('#idResult').innerHTML = h;
  $$('#idResult [data-try]').forEach(b => b.onclick = guard(async () => {
    S.gains = clone(r.rules[+b.dataset.try].gains); renderGains(); showTab('bench'); await runTrial(); persist();
  }));
}

// ------------------------------------------------------------------ CSV
function csvHeader() {
  const txt = $('#csvText').value; const first = txt.replace(/^﻿/, '').split(/\r?\n/).find(l => l.trim() && !l.startsWith('#')) || '';
  const sep = first.includes('\t') ? '\t' : first.includes(';') ? ';' : ',';
  const cols = first.split(sep).map(s => s.trim()).filter(Boolean);
  // 短关键字（u、y、sp）要求整列名匹配，避免 "measurement" 被当成 u
  const hit = (c, k) => { const l = c.toLowerCase(); return k.length <= 2 ? (l === k || l.split(/[^a-z0-9]+/).includes(k)) : l.includes(k); };
  const guess = (keys, def) => { for (const k of keys) { const c = cols.find(x => hit(x, k)); if (c) return c; } return def; };
  const opts = (sel) => '<option value="">（无）</option>' + cols.map(c => `<option ${c === sel ? 'selected' : ''}>${esc(c)}</option>`).join('');
  $('#csvMap').innerHTML = `
    <label>时间列<select id="mTime">${opts(guess(['time', 'timestamp', '时间'], cols[0]))}</select></label>
    <label>时间单位<select id="mUnit"><option value="s">秒</option><option value="ms" ${/ms/i.test(guess(['time', 'timestamp'], '')) ? 'selected' : ''}>毫秒</option><option value="us">微秒</option><option value="min">分钟</option></select></label>
    <label>设定值列<select id="mSp">${opts(guess(['setpoint', 'target', 'sp', '设定', '目标']))}</select></label>
    <label>测量值列<select id="mY">${opts(guess(['measurement', 'input', 'pv', 'feedback', '测量', 'temp', 'speed', 'y']))}</select></label>
    <label>控制输出列（u）<select id="mU">${opts(guess(['output', 'pwm', 'duty', '输出', 'u']))}</select></label>
    <label>输出范围（饱和判定，可空）<input id="mLim" placeholder="例如 0,100"></label>
    <label class="chk full"><input type="checkbox" id="mDrop"> 剔除无效行后继续（不会插值补点）</label>`;
}
function csvDemo() {
  if (!S.last) return toast('先在工作台运行一次仿真', true);
  const d = S.last.trace.data;
  const lines = ['time_ms,setpoint,measurement,output'];
  for (let i = 0; i < d.timestamp_s.length; i++) lines.push([Math.round(d.timestamp_s[i] * 1000), d.setpoint[i], (+d.measurement_y[i]).toFixed(5), (+d.output_u[i]).toFixed(5)].join(','));
  $('#csvText').value = lines.join('\n'); csvHeader(); toast('已用当前仿真曲线生成示例 CSV（这是仿真数据，仅供演示流程）');
}
async function runCsv() {
  const text = $('#csvText').value; if (!text.trim()) return toast('请先选择或粘贴 CSV', true);
  const mapping = { time: $('#mTime').value, setpoint: $('#mSp').value, measurement: $('#mY').value, output: $('#mU').value };
  Object.keys(mapping).forEach(k => { if (!mapping[k]) delete mapping[k]; });
  const lim = $('#mLim').value.split(',').map(Number).filter(isFinite);
  const r = await api('/api/csv', { text, mapping, time_unit: $('#mUnit').value, drop_invalid: $('#mDrop').checked, output_limits: lim.length === 2 ? lim : null, project_id: S.projectId });
  let h = `<div class="panel"><div class="panel-h"><b>分析结果</b>${badge(r.mode || '离线', 'muted')}${r.id ? `<small>记录 ${esc(r.id)}</small>` : ''}</div>`;
  h += (r.errors || []).map(e => `<div class="msgs"><div class="m err">✖ ${esc(e)}</div></div>`).join('') + (r.warnings || []).map(e => `<div class="msgs"><div class="m warn">⚠ ${esc(e)}</div></div>`).join('');
  if (r.invalid_rows && r.invalid_rows.length) h += `<details><summary>无效行（前 ${r.invalid_rows.length} 条）</summary><pre class="code">${esc(r.invalid_rows.join('\n'))}</pre></details>`;
  if (r.sampling) h += `<div class="kv"><span>有效行</span><span>${r.rows_valid}/${r.rows_total}</span><span>采样间隔中位数</span><span>${fmt(r.sampling.median_dt_s)} s（抖动 ${pct(r.sampling.relative_jitter)}）</span><span>时长</span><span>${fmt(r.sampling.duration_s)} s</span><span>倒序/重复/异常间隔</span><span>${r.sampling.backwards_count}/${r.sampling.duplicate_count}/${r.sampling.gap_count}</span></div>`;
  h += `<canvas id="chartCsv" class="chart"></canvas><canvas id="chartCsvU" class="chart small"></canvas>`;
  if (r.metrics) {
    const m = r.metrics;
    h += `<h4>闭环性能（${esc(m.evaluation_signal || '')}）</h4><div class="metrics">${[['IAE', fmt(m.iae)], ['归一化|误差|', pct(m.normalized_mean_abs_error)], ['超调', pct(m.overshoot_fraction)], ['调节时间', m.settling_time_s == null ? '未观察到' : fmt(m.settling_time_s) + ' s'], ['末段|误差|', fmt(m.tail_mean_abs_error)], ['饱和', pct(m.saturation_fraction)]].map(([k, v]) => `<div class="metric"><div class="k">${k}</div><div class="v">${v}</div></div>`).join('')}</div>`;
    h += `<div class="diag" style="margin-top:8px">${(r.diagnosis || []).map(d => `<div class="it ${d.level}"><b>${esc(d.text)}</b><span>${esc(d.suggestion)}</span></div>`).join('')}</div>`;
  }
  if (r.steady) h += `<div class="kv"><span>平均误差</span><span>${fmt(r.steady.mean_error)}</span><span>平均|误差|</span><span>${fmt(r.steady.mean_abs_error)}</span><span>测量标准差</span><span>${fmt(r.steady.std_measurement)}</span></div>`;
  if (r.identification) {
    h += '<h4>对象辨识（后 30% 数据做验证）</h4><table class="table"><tr><th>模型</th><th>参数</th><th>训练拟合度</th><th>验证拟合度</th></tr>' + r.identification.candidates.map(c => `<tr><td>${c.model.toUpperCase()}</td><td class="num">${Object.entries(c.params).map(([k, v]) => k + '=' + fmt(v)).join('，')}</td><td class="num">${fmt(c.fit_train_percent)}%</td><td class="num">${c.fit_validation_percent == null ? '—' : fmt(c.fit_validation_percent) + '%'}</td></tr>`).join('') + '</table>';
  }
  if (r.suggestions) {
    h += `<h4>整定建议 ${badge('建议模式：未在设备上验证', 'warn')}</h4><p class="desc">${esc(r.suggestions.note)}；方向 ${r.suggestions.direction > 0 ? '+1' : '-1'}</p><table class="table"><tr><th>规则</th><th>结构</th><th>Kp</th><th>Ki</th><th>Kd</th><th></th></tr>` +
      r.suggestions.rules.map((x, i) => `<tr><td>${esc(x.rule)}</td><td>${x.structure}</td>${x.gains.map(g => `<td class="num">${fmt(g)}</td>`).join('')}<td><button class="small" data-csvtry="${i}">在辨识模型上仿真</button></td></tr>`).join('') + '</table>';
  }
  h += '</div>';
  $('#csvReport').innerHTML = h;
  if (r.series) {
    const sr = r.series, ser = [{ x: sr.t, y: sr.y, color: '--c1', label: '测量' }];
    if (sr.sp) ser.push({ x: sr.t, y: sr.sp, color: '--c2', label: '设定', step: true });
    if (r.identification) ser.push({ x: sr.t.slice(0, r.identification.best.prediction.length), y: r.identification.best.prediction, color: '--c4', label: '辨识模型', dash: [5, 3] });
    new LineChart($('#chartCsv'), { xLabel: '时间 s' }).set(ser);
    if (sr.u) new LineChart($('#chartCsvU'), {}).set([{ x: sr.t, y: sr.u, color: '--c3', label: 'u' }]); else $('#chartCsvU').hidden = true;
  }
  $$('#csvReport [data-csvtry]').forEach(b => b.onclick = guard(async () => {
    const c = r.identified_case; c.controller = { mode: r.suggestions.rules[+b.dataset.csvtry].structure };
    S.case = c; S.gains = clone(r.suggestions.rules[+b.dataset.csvtry].gains); S.inner = null; S.ghost = null;
    renderAll(); showTab('bench'); await runTrial(); persist(); toast('已载入辨识模型（离线建议，非设备验证）');
  }));
}

// ------------------------------------------------------------------ 设备
async function devStatus() {
  const s = await api('/api/device/status');
  const label = { serial_device: '已连接 · 串口设备（真实硬件）', host_c_firmware: '已连接 · 主机版固件（模型代替硬件）', virtual_device: '已连接 · 虚拟设备（仿真数据）' };
  $('#devBadge').textContent = s.connected ? (label[s.source] || s.source) + (s.protocol ? ' · ' + s.protocol : '') : '未连接';
  $('#devBadge').className = 'badge ' + (s.connected ? (s.source === 'serial_device' ? 'ok' : 'warn') : 'muted');
  $('#devPort').innerHTML = s.ports.available ? (s.ports.ports.map(p => `<option value="${esc(p.device)}">${esc(p.device)} ${esc(p.description)}</option>`).join('') || '<option value="">未发现串口（插上开发板后点“刷新串口”）</option>') : `<option value="">${esc(s.ports.reason)}</option>`;
  for (const [k, ok] of Object.entries(s.host_fw_available || {})) {
    const o = $(`#devKind option[value="${k}"]`);
    if (o && !ok) { o.disabled = true; if (!o.textContent.includes('未编译')) o.textContent += '（未编译：运行 tools/firmware_build.py）'; }
  }
}
function devBody() {
  return { kind: $('#devKind').value, protocol: $('#devProto').value, port: $('#devPort').value, baud: +$('#devBaud').value, case: S.case,
    time_scale: +$('#devScale').value, confirm_real_device: $('#devConfirm').checked, allow_no_stop: $('#devNoStop').checked };
}
async function devConnect() {
  const r = await api('/api/device/connect', devBody());
  toast('已连接：' + r.info); devStatus(); $('#devSelf').innerHTML = '';
}
async function devSelfTest() {
  const r = await api('/api/device/selftest', { seconds: 1.0 });
  $('#devSelf').innerHTML = `<div class="checklist"><div class="panel-h"><b>协议自检</b>${badge(`${r.passed}/${r.total} 通过`, r.passed === r.total ? 'ok' : 'err')}${srcBadge(r.source)}</div>` +
    r.checks.map(c => `<div class="ck"><span class="${c.passed ? 'pass' : 'fail'}">${c.passed ? '✓' : '✗'}</span><span><b>${esc(c.name)}</b>：${esc(c.detail)}</span></div>`).join('') + '</div>';
}
async function devIdentify() {
  const lim = S.case.output_limits, span = lim[1] - lim[0];
  const u0 = Number($('#idU0').value || 0), u1 = $('#idU1').value === '' ? +(lim[0] + 0.3 * span + (lim[0] < 0 ? 0.5 * span : 0)).toFixed(4) : Number($('#idU1').value);
  if (!confirm(`设备将停止闭环，手动输出 ${u0} → ${u1}（单位：${unitU()}），持续 ${S.case.duration_s}s。确认执行器和机械可以承受？`)) return;
  const mode = ((S.case.controller || {}).mode || 'PID');
  const r = await api('/api/device/identify', { case: S.case, u0, u1, safety: { y_min: +$('#safeMin').value, y_max: +$('#safeMax').value }, mode, project_id: S.projectId });
  let h = `<p class="desc">${srcBadge(r.source)} 开环辨识 ${esc(r.id)}：${r.status === 'completed' ? '完成' : badge('中止：' + r.stop_reason, 'err')}，样本 ${r.samples}。${esc(r.note)}</p>`;
  (r.warnings || []).forEach(w => { h += `<div class="msgs"><div class="m warn">⚠ ${esc(w)}</div></div>`; });
  if (r.model) h += `<div class="kv"><span>模型</span><span>${r.model.model.toUpperCase()}：${Object.entries(r.model.params).map(([k, v]) => k + '=' + fmt(v)).join('，')}</span><span>拟合度（训练/验证）</span><span>${fmt(r.model.fit_train_percent)}% / ${fmt(r.model.fit_validation_percent)}%</span><span>方向提示</span><span>${r.direction_hint > 0 ? '+1' : '-1'}${r.direction_hint !== (S.case.direction || 1) ? ' ' + badge('与工作台方向不一致！', 'err') : ''}</span></div>`;
  h += `<canvas id="chartDevId" class="chart small"></canvas>`;
  if (r.rules && r.rules.length) h += '<table class="table"><tr><th>规则</th><th>结构</th><th>Kp</th><th>Ki</th><th>Kd</th><th></th></tr>' + r.rules.map((x, i) => `<tr><td>${esc(x.rule)}</td><td>${x.structure}</td>${x.gains.map(g => `<td class="num">${fmt(g)}</td>`).join('')}<td><button class="small" data-devrule="${i}">设为工作台参数</button></td></tr>`).join('') + '</table><p class="desc">建议先用表中第一行（保守）在设备上做一次阶跃实验，再用设备在环整定细调。</p>';
  $('#devResult').innerHTML = h;
  const d = r.trace.data;
  if (d.timestamp_s) new LineChart($('#chartDevId'), { xLabel: '设备时间 s' }).set([{ x: d.timestamp_s, y: d.y, color: '--c1', label: '测量' }, { x: d.timestamp_s, y: d.u, color: '--c3', label: '输出 u', noScale: true }]);
  $$('#devResult [data-devrule]').forEach(b => b.onclick = () => { S.gains = clone(r.rules[+b.dataset.devrule].gains); renderGains(); persist(); toast('已设为工作台参数（尚未写入设备）'); });
}
async function devAutopilot() {
  const lim = (S.case && S.case.output_limits) || [];
  const lo = $('#apLo').value === '' ? lim[0] : +$('#apLo').value, hi = $('#apHi').value === '' ? lim[1] : +$('#apHi').value;
  const ymin = +$('#safeMin').value, ymax = +$('#safeMax').value;
  if (!(isFinite(lo) && isFinite(hi) && hi > lo)) throw new Error('请填写执行器输出范围（下限 < 上限）');
  if (!(isFinite(ymin) && isFinite(ymax) && Math.abs(ymin) < 1e8 && Math.abs(ymax) < 1e8 && ymax > ymin)) throw new Error('请在“测量安全下限/上限”填写有限的安全范围（越界立即 STOP）');
  if (!confirm(`全自动整定会：停闭环 → 手动输出做开环阶跃 → 多次闭环阶跃实验 → 写入最终参数。
输出范围 [${lo}, ${hi}]，测量安全范围 [${ymin}, ${ymax}]（越界立即 STOP）。
确认执行器和机械可以承受、现场可随时断电？`)) return;
  const b = { output_limits: [lo, hi], y_min: ymin, y_max: ymax, objective: $('#apObj').value, project_id: S.projectId, max_openloop_s: +$('#apMaxOl').value || 60 };
  if ($('#apTarget').value !== '') b.target = +$('#apTarget').value;
  if ($('#apMode').value) b.mode = $('#apMode').value;
  if ($('#apBudget').value !== '') b.budget = +$('#apBudget').value;
  const snap = await api('/api/device/autopilot', b);
  S.apJob = snap.id; $('#apBtn').disabled = true; $('#apCancel').disabled = false;
  $('#apOut').innerHTML = '<p class="desc">已启动…</p>';
  pollAutopilot();
}
async function pollAutopilot() {
  let s;
  try { s = await api(`/api/job?id=${S.apJob}`); } catch (e) { toast(e.message, true); return; }
  const log = (s.log || []).map(l => `<div class="ck"><span class="pass">•</span><span><b>${esc(l.phase)}</b> ${esc(l.text)} <small>${l.t}s</small></span></div>`).join('');
  let h = `<div class="checklist"><div class="panel-h"><b>全自动整定</b>${badge(s.state, s.state === 'COMPLETED' ? 'ok' : s.state === 'FAILED' ? 'err' : 'muted')}<small>在环实验 ${s.evals || 0} 次，用时 ${fmt(s.elapsed_s)}s</small></div>${log}</div>`;
  if (s.error) h += `<div class="msgs"><div class="m err">✗ ${esc(s.error)}</div></div>`;
  const r = s.result;
  if (r) {
    const p = r.model.params, g = r.final_gains;
    h += `<div class="kv"><span>模型</span><span>${r.model.model === 'fopdt' ? '一阶+滞后' : '积分对象'}：${Object.entries(p).map(([k, v]) => k + '=' + fmt(v)).join('，')}（验证拟合度 ${fmt(r.model.fit_validation_percent)}%）</span>
      <span>实验配置</span><span>周期 ${fmt(r.case.dt * 1000)}ms，窗口 ${fmt(r.case.duration_s)}s，目标 ${fmt(r.case.initial_y)} → ${fmt(r.case.target)}，结构 ${esc(r.case.controller.mode)}</span>
      <span>规则初值</span><span>[${r.initial.gains.map(fmt).join(', ')}]（${esc(r.initial.rule)}）</span>
      <span><b>最终参数</b></span><span><b>Kp=${fmt(g[0])} Ki=${fmt(g[1])} Kd=${fmt(g[2])}</b>（${esc(r.final_from)}，已写入设备并读回核对）</span>
      <span>位置式预乘 T</span><span>${r.forms.discrete_positional ? Object.entries(r.forms.discrete_positional).filter(([k]) => k !== '说明').map(([k, v]) => k + '=' + fmt(v)).join('，') : '—'}</span></div>`;
    h += '<div class="table-wrap"><table class="table"><tr><th>复测</th><th>参数</th><th>评分J</th><th>归一化误差</th><th>超调</th><th>调节 s</th><th>稳态输出纹波</th></tr>' +
      r.validation.runs.map(x => `<tr><td>${esc(x.candidate)}</td><td class="num">[${x.gains.map(fmt).join(', ')}]</td><td class="num">${fmt(x.J)}</td><td class="num">${pct(x.normalized_mean_abs_error)}</td><td class="num">${pct(x.overshoot_fraction)}</td><td class="num">${x.settling_time_s == null ? '—' : fmt(x.settling_time_s)}</td><td class="num">${fmt(x.tail_output_std)}</td></tr>`).join('') + '</table></div>';
    (r.warnings || []).forEach(w => { h += `<div class="msgs"><div class="m warn">⚠ ${esc(w)}</div></div>`; });
    h += `<div class="row"><button class="small primary" id="apLoad">载入工作台（自动生成的对象 + 最终参数）</button></div>`;
  }
  $('#apOut').innerHTML = h;
  if (r) $('#apLoad').onclick = () => { S.case = clone(r.case); S.gains = clone(r.final_gains); renderAll(); persist(); toast('已载入工作台'); };
  if (['COMPLETED', 'FAILED', 'CANCELLED'].includes(s.state)) { $('#apBtn').disabled = false; $('#apCancel').disabled = true; return; }
  setTimeout(pollAutopilot, 800);
}
async function devLog() {
  const rows = await api('/api/device/log?n=200');
  $('#devLogPanel').hidden = false;
  $('#devLog').textContent = rows.map(r => `${new Date(r.t * 1000).toLocaleTimeString()}  ${r.tx ? '→ ' + r.tx : '← ' + r.rx}`).join('\n') || '（暂无）';
}
async function devMonitor() {
  const b = devBody(); b.seconds = +$('#monSec').value; b.project_id = S.projectId; b.format = $('#monFmt').value;
  if (b.format === 'numeric') {
    const c = {}; const put = (k, el) => { const v = parseInt($(el).value); if (v > 0) c[k] = v; };
    put('measurement', '#monY'); put('setpoint', '#monSp'); put('output', '#monU'); b.columns = c;
    if ($('#monPeriod').value) b.period_s = +$('#monPeriod').value;
  }
  const r = await api('/api/device/monitor', b);
  let h = `<p class="desc">${badge('只读监视', 'muted')} 格式 ${esc(r.format || '未识别')}，有效帧 ${r.rows}${r.columns_found ? '，每行 ' + r.columns_found + ' 列' : ''}${r.rejected ? '，丢弃 ' + r.rejected : ''}。${esc(r.timing || '')} ${esc(r.note)}</p>`;
  if (r.other_lines && r.other_lines.length) h += `<details><summary>非数据行（最后 ${r.other_lines.length} 条）</summary><pre class="code">${esc(r.other_lines.join('\n'))}</pre></details>`;
  if (r.rows) h += `<canvas id="chartMon" class="chart small"></canvas><div class="row"><button class="small primary" id="monToCsv">送到“数据分析 CSV”</button></div>`;
  $('#devResult').innerHTML = h;
  if (r.rows) {
    const d = r.trace.data;
    const colors = ['--c1', '--c2', '--c3', '--c4', '--c5', '--c6'];
    const ser = r.format === 'numeric'
      ? Object.keys(d).filter(k => /^c\d+$/.test(k)).map((k, i) => ({ x: d.timestamp_s, y: d[k], color: colors[i % 6], label: '第' + k.slice(1) + '列' }))
      : [{ x: d.timestamp_s, y: d.setpoint, color: '--c2', label: '设定', step: true }, { x: d.timestamp_s, y: d.measurement_y, color: '--c1', label: '测量' }];
    new LineChart($('#chartMon'), { xLabel: r.format === 'numeric' ? '时间 s（' + (r.timing || '') + '）' : '设备时间 s' }).set(ser);
    $('#monToCsv').onclick = () => { $('#csvText').value = r.csv; csvHeader(); showTab('csv'); toast('已填入 CSV 文本，可直接点“分析”'); };
  }
}
async function devTrial() {
  const mode = (S.case.controller || {}).mode;
  const r = await api('/api/device/trial', { case: S.case, gains: currentGains(mode, S.gains), safety: { y_min: +$('#safeMin').value, y_max: +$('#safeMax').value }, project_id: S.projectId });
  const m = r.result.metrics || {};
  const w = r.result.write_confirmation;
  const wtxt = w ? (w.readback_verified ? badge('写入已读回确认', 'ok') : badge('未读回确认', 'warn')) : '';
  $('#devResult').innerHTML = `<p class="desc">${srcBadge(r.source)} ${wtxt} 实验 ${esc(r.id)}：${r.status === 'completed' ? '完成' : badge('中止：' + r.result.stop_reason, 'err')}，帧 ${r.result.frames}，拒绝旧帧 ${r.result.frames_rejected}；超调 ${pct(m.overshoot_fraction)}，调节 ${m.settling_time_s == null ? '未观察到' : fmt(m.settling_time_s) + 's'}，归一化 IAE ${pct(m.normalized_mean_abs_error)}${r.result.safety_note ? '<br>' + esc(r.result.safety_note) : ''}</p>
    <div class="row"><label class="chk"><input type="checkbox" id="devCmpSim" checked> 叠加工作台仿真曲线（同参数、同切换时刻）对比</label></div><canvas id="chartDev" class="chart small"></canvas>`;
  const d = r.trace.data;
  const draw = async () => {
    const ser = [{ x: d.timestamp_s, y: d.setpoint, color: '--c2', label: '设定', step: true }, { x: d.timestamp_s, y: d.measurement_y, color: '--c1', label: '设备回报测量' }];
    if ($('#devCmpSim').checked) {
      const c = clone(S.case);
      const ch = d.setpoint.findIndex(v => Math.abs(v - c.target) < 1e-6 * Math.max(1, Math.abs(c.target)));
      if (ch >= 0) c.step_time = d.timestamp_s[ch];
      delete c.setpoint_profile;
      const sim = await api('/api/trial', { case: c, gains: currentGains(mode, S.gains), seed: 0, project_id: S.projectId, note: '设备实验对照仿真' });
      ser.push({ x: sim.trace.data.timestamp_s, y: sim.trace.data.plant_y_true, color: '--ghost', label: '仿真（同参数）', dash: [5, 3] });
    }
    new LineChart($('#chartDev'), { xLabel: '设备时间 s' }).set(ser);
  };
  if (d.timestamp_s) { await draw(); $('#devCmpSim').onchange = guard(draw); }
}
async function devTune() {
  const mode = ((S.case.controller || {}).mode || 'PID').toUpperCase();
  const snap = await api('/api/autotune', { device: true, case: S.case, project_id: S.projectId, request: { budget: +$('#devBudget').value, initial: currentGains(mode, S.gains), mode, objective: $('#objective').value, safety: { y_min: +$('#safeMin').value, y_max: +$('#safeMax').value }, time_limit_s: 600 } });
  S.job = snap.id; S.jobSince = 0; S.history = [];
  $('#devResult').innerHTML = '<p class="desc">设备在环整定已启动，进度显示在“调参工作台 → 自动整定”。</p>';
  $('#tuneBtn').disabled = true; $('#cancelBtn').disabled = false; pollJob();
}

// ------------------------------------------------------------------ 代码
async function renderCode() {
  if (!S.case) return;
  const mode = (S.case.controller || {}).mode;
  const r = await api('/api/codegen', { kind: $('#codeKind').value, gains: currentGains(mode, S.gains), case: S.case });
  $('#codeOut').textContent = r.code;
  const f = r.forms;
  const row = (name, o) => `<tr><td>${name}</td><td class="num">${Object.entries(o).filter(([k]) => k !== '说明').map(([k, v]) => `${k}=${typeof v === 'number' ? fmt(v) : v === null ? '∞/无' : esc(v)}`).join('，')}</td><td class="small-text">${esc(o['说明'] || '')}</td></tr>`;
  $('#formsOut').innerHTML = `<p class="desc">方向 direction = ${f.direction}${S.case.cascade ? '（以下为外环参数；内环请切换工作台参数后再导出）' : ''}</p><div class="table-wrap"><table class="table"><tr><th>形式</th><th>数值</th><th>含义</th></tr>` +
    [['并联（本软件）', f.parallel], ['理想/标准 Kc,Ti,Td', f.ideal_standard], ['串联(相互作用)', f.series_interacting], ['位置式预乘 T', f.discrete_positional], ['增量式', f.discrete_incremental], ['MATLAB/Simulink', f.matlab_simulink]]
      .filter(([, o]) => o).map(([n, o]) => row(n, o)).join('') + '</table></div>';
}

// ------------------------------------------------------------------ 记录
async function refreshRecords() {
  const list = await api(`/api/experiments?project_id=${encodeURIComponent(S.projectId)}&limit=300${$('#recKind').value ? '&kind=' + $('#recKind').value : ''}`);
  const kind = { trial: '仿真实验', autotune: '自动整定', robustness: '鲁棒性', device_trial: '设备实验', csv_analysis: 'CSV 分析', identify_relay: '继电辨识', identify_step: '阶跃辨识' };
  $('#recTable').innerHTML = '<tr><th></th><th>编号</th><th>时间</th><th>类型</th><th>来源</th><th>对象</th><th>参数</th><th>状态/结论</th><th>归一化IAE</th><th>超调</th><th>调节</th><th>判据</th><th>操作</th></tr>' +
    list.map(x => `<tr><td>${x.kind === 'trial' || x.kind === 'device_trial' ? `<input type="checkbox" data-sel="${x.id}">` : ''}</td>
      <td class="num">${esc(x.id)}</td><td class="num">${esc(x.created)}</td><td>${esc(kind[x.kind] || x.kind)}</td><td>${srcBadge(x.source)}</td>
      <td>${esc(x.case_name || '')}</td><td class="num">${x.gains ? '[' + x.gains.map(fmt).join(', ') + ']' : ''}${x.inner_gains ? '<br>内[' + x.inner_gains.map(fmt).join(', ') + ']' : ''}</td>
      <td>${x.conclusion ? badge(x.conclusion, (CONCL[x.conclusion] || [])[1]) : esc(x.status || '')}</td>
      <td class="num">${pct(x.nmae)}</td><td class="num">${pct(x.overshoot)}</td><td class="num">${x.settling == null ? '—' : fmt(x.settling)}</td><td>${esc(x.task || '')}</td>
      <td><a href="#" data-view="${x.id}">查看</a> <a href="/api/export?id=${x.id}&fmt=json">JSON</a> ${x.kind.includes('trial') ? `<a href="/api/export?id=${x.id}&fmt=csv">CSV</a> <a href="#" data-use="${x.id}">载入</a>` : ''}</td></tr>`).join('');
  $$('#recTable [data-view]').forEach(a => a.onclick = guard(async e => { e.preventDefault(); await viewRecord(a.dataset.view); }));
  $$('#recTable [data-use]').forEach(a => a.onclick = guard(async e => {
    e.preventDefault(); const r = await api('/api/experiment?id=' + a.dataset.use + '&trace=0');
    if (r.case) { S.case = r.case; S.gains = r.gains; S.inner = r.inner_gains; renderAll(); showTab('bench'); await runTrial(); persist(); }
  }));
}
async function viewRecord(id) {
  const r = await api('/api/experiment?id=' + id + '&trace=0');
  const box = $('#recDetail'); box.hidden = false;
  const res = r.result || {};
  let h = `<div class="panel-h"><b>${esc(id)}</b>${srcBadge(r.source)}<small>软件 ${esc(r.software_version)} · 算法 ${esc(r.algorithm_version)} · 配置 ${esc(r.config_id || '')}</small></div>`;
  if (r.kind === 'autotune') {
    const main = res.outer || res;
    h += `<div class="kv"><span>结论</span><span>${esc(res.conclusion)}：${esc(res.conclusion_text)}</span><span>停止原因</span><span>${esc(main.stop_reason)}</span><span>评估/预算</span><span>${main.evaluations}/${main.budget}</span>
      <span>目标/约束</span><span>${esc(JSON.stringify(main.constraints))} ${esc(JSON.stringify(main.targets))}</span><span>算法信息</span><span>${esc((main.model_info_used || []).join('；'))}</span></div>`;
  }
  h += `<details><summary>完整记录 JSON</summary><pre class="code tall">${esc(JSON.stringify(r, null, 1).slice(0, 200000))}</pre></details>`;
  box.innerHTML = h; box.scrollIntoView({ behavior: 'smooth' });
}
async function compareSelected() {
  const ids = $$('#recTable [data-sel]:checked').map(x => x.dataset.sel);
  if (ids.length < 2) return toast('请至少勾选两条实验记录', true);
  const r = await api('/api/compare', { ids });
  $('#cmpPanel').hidden = false; $('#cmpNote').textContent = r.note;
  const colors = ['--c1', '--c2', '--c3', '--c4', '--c5', '--c6'];
  chart('chartCmp', { xLabel: '时间 s' }).set(r.rows.map((x, i) => ({ x: x.trace.data.timestamp_s, y: x.trace.data.plant_y_true, color: colors[i % 6], label: x.id.slice(-9) + ' ' + (x.gains || []).map(fmt).join('/') })));
  $('#cmpTable').innerHTML = '<tr><th>编号</th><th>参数</th><th>种子</th><th>配置</th><th>归一化IAE</th><th>超调</th><th>调节</th><th>上升</th><th>饱和</th><th>判据</th></tr>' + r.rows.map((x, i) => `<tr>
    <td><span class="badge" style="color:var(${colors[i % 6]})">■</span> ${esc(x.id)}</td><td class="num">[${(x.gains || []).map(fmt).join(', ')}]</td><td>${x.seed ?? '—'}</td><td class="num">${esc(x.config_id)}</td>
    <td class="num">${pct(x.metrics.normalized_mean_abs_error)}</td><td class="num">${pct(x.metrics.overshoot_fraction)}</td><td class="num">${x.metrics.settling_time_s == null ? '未观察到' : fmt(x.metrics.settling_time_s)}</td>
    <td class="num">${fmt(x.metrics.rise_time_s)}</td><td class="num">${pct(x.metrics.saturation_fraction)}</td><td>${esc(x.task || '')}</td></tr>`).join('');
}

// ------------------------------------------------------------------ AI
function renderAiStatic() {
  if (!S.caps) return;
  const root = S.caps.root;
  const mode = S.case ? ((S.case.controller || {}).mode || 'PID') : 'PID';
  $('#aiPrompt').textContent = `请在目录 ${root} 中协助我整定 PID。先读 AGENTS.md 了解约定与工具。
当前模板：${S.case ? S.case.id + '（' + S.case.name + '）' : '（未选）'}，结构 ${mode}，当前参数 [${S.gains.map(v => +(+v).toPrecision(5)).join(', ')}]。
工作方式：
1. 用 python pidtune_cli.py trial / diagnose 运行并阅读实验结果（指标、诊断、赛题判据）；
2. 每轮根据数据提出下一组参数，用 python pidtune_cli.py propose 提交（本地会校验并运行）；
3. 必要时运行 python pidtune_cli.py autotune 做本地搜索，再用 robustness 做未参与搜索的验证；
4. 不要修改 vendor_benchmark/ 下的评测器和用例；结论以本地指标为准，并如实说明未满足的目标和仿真局限。`;
  $('#mcpSnippet').textContent = JSON.stringify({ mcpServers: { pidtune: { command: 'python', args: [root.replace(/\\/g, '/') + '/mcp_server.py'] } } }, null, 2) +
    `\n\n# 或命令行：claude mcp add pidtune -- python "${root}\\mcp_server.py"\n# Codex：在 ~/.codex/config.toml 加入 [mcp_servers.pidtune] command="python" args=["${root.replace(/\\/g, '/')}/mcp_server.py"]`;
}
async function aiLoad() {
  const s = await api('/api/ai/settings');
  $('#aiProvider').value = s.provider || ''; $('#aiBase').value = s.base_url || ''; $('#aiModel').value = s.model || '';
  $('#aiState').textContent = (s.api_key_set ? '已保存密钥。' : '未保存密钥。') + s.status;
}
async function aiSave() {
  await api('/api/ai/settings', { provider: $('#aiProvider').value, base_url: $('#aiBase').value, model: $('#aiModel').value, api_key: $('#aiKey').value });
  $('#aiKey').value = ''; aiLoad(); toast('已保存（仅本机）');
}
async function aiSuggest() {
  const hist = S.history.length ? S.history : [];
  const locks = {}; NAMES.forEach((n, i) => { if (S.locks[n]) locks[n] = S.gains[i]; });
  const r = await api('/api/ai/suggest', { case: S.case, history: hist, locks, constraints: readCons('c') });
  const v = r.validation;
  $('#aiOut').innerHTML = `<div class="box"><div class="kv"><span>AI 建议</span><span>[${v.gains.map(fmt).join(', ')}] ${r.reply.done ? badge('AI 认为已完成（仅建议）', 'warn') : ''}</span><span>理由</span><span>${esc(r.reply.reason || '')}</span>
    <span>本地校验</span><span>${v.ok ? badge('通过', 'ok') : badge('拒绝', 'err') + ' ' + esc(v.errors.join('；'))}</span></div>
    ${v.ok ? '<button class="primary small" id="aiRun">运行该候选</button>' : ''}</div>`;
  if ($('#aiRun')) $('#aiRun').onclick = guard(async () => { S.gains = v.gains; renderGains(); showTab('bench'); await runTrial(); persist(); });
}

function renderSupport() {
  $('#supportTable').innerHTML = '<tr><th>功能</th><th>状态</th></tr>' + S.caps.support_matrix.map(r => `<tr><td>${esc(r.feature)}</td><td>${badge(r.status, r.status.startsWith('已支持') ? 'ok' : r.status.startsWith('未') ? 'muted' : 'warn')}</td></tr>`).join('');
}

window.addEventListener('DOMContentLoaded', () => { csvHeader(); guard(init)(); });
