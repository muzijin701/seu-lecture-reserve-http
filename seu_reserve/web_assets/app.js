'use strict';

if (typeof Promise.withResolvers !== 'function') {
  Promise.withResolvers = function () {
    let resolve, reject;
    const promise = new this((res, rej) => { resolve = res; reject = rej; });
    return { promise, resolve, reject };
  };
}
if (typeof Array.prototype.toReversed !== 'function') {
  Array.prototype.toReversed = function () { return Array.from(this).reverse(); };
}
if (typeof AbortSignal !== 'undefined' && typeof AbortSignal.timeout !== 'function') {
  AbortSignal.timeout = function (ms) {
    const controller = new AbortController();
    setTimeout(() => controller.abort(new DOMException('TimeoutError', 'TimeoutError')), ms);
    return controller.signal;
  };
}

/* 管理台单页：左侧账号侧栏 + 主区固定网格（状态栏、配置、运行记录、活动、我的活动、接口响应）。
   全部区域随选中账号一起刷新；接口响应的展开状态跨 2 秒刷新保持。 */
const APP_TITLE = '东南大学素养讲座预约控制台';
const DATE_TIME_FMT = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
});
const CLOCK_FMT = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
});
const $ = id => document.getElementById(id);

const SCHOOL_ENDPOINTS = ['queryActivityList.do', 'queryMyActivityList.do', 'vcode.do', 'addReservation.do'];
const ENDPOINT_LABELS = {
  'queryActivityList.do': '活动列表',
  'queryMyActivityList.do': '我的活动',
  'vcode.do': '预约验证码',
  'addReservation.do': '提交预约',
};

const phases = {
  starting: '正在启动', authentication: '正在登录学校', my_activities: '核对已有预约', activities: '查询讲座',
  captcha: '识别预约验证码', submitting: '提交预约中', confirming: '核对提交结果', waiting: '等待下次查询',
  manual_required: '等待人工处理', done: '参考目标已达成（继续运行）', stopped: '已停止', failed: '运行异常',
};

const availabilityLabels = {
  candidate: '可预约', reservation_not_started: '尚未开放', reservation_ended: '预约已结束',
  capacity_full: '名额已满', already_reserved: '已有预约', not_reservable: '当前不可预约',
  invalid_activity_time: '活动时间无法读取',
};

const reservationLabels = { reserved: '已预约', cancelled: '已取消', violation: '违约', unknown: '状态待确认' };

const runKindLabels = { task: '任务', auth: '认证', submission: '提交', request_error: '请求错误', notice: '提示' };
const runKindClasses = { task: 'task', auth: 'auth', request_error: 'error', notice: 'notice' };
const outcomeLabels = {
  success: '成功', ok: '成功', accepted: '学校已接受', started: '已启动', sent: '已发送',
  reported_success: '学校确认成功', submitted: '已提交', rejected: '未成功',
  violation_restricted: '违约禁约', rate_limited: '请求频繁',
  captcha_wrong: '验证码错误', not_started: '尚未开始', failed: '失败',
  request_not_sent: '请求未发出', not_sent: '请求未发出',
};

const errors = {
  login_rejected: '管理员账号或密码错误。',
  login_rate_limited: '登录尝试过于频繁，请稍后再试。',
  authentication_required: '登录已失效，请重新登录。',
  local_token_required: '本机模式已开启保护，请通过终端打印的启动链接访问。',
  host_rejected: '请求主机名不受信任，请通过本机地址访问。',
  csrf_rejected: '登录状态已变化，请刷新页面后重试。',
  account_exists: '这个账号已添加。',
  account_not_found: '账号已被删除，请选择其他账号。',
  account_already_running: '该账号已在运行。',
  account_stopping: '账号正在停止，请稍后再试。',
  account_identity_immutable: '一卡通号不可修改。',
  account_deleting: '账号正在清理，请重试删除。',
  reservation_protected: '仍有待确认预约或时间占位，请先启动账号完成核对。',
  configuration_conflict: '配置已被修改，请重新加载后再保存；你的输入仍保留。',
  mail_configuration_invalid: '公共发信配置无效，请检查服务器配置，或清空此账号收信邮箱。',
  mail_disabled: '填写收信邮箱后才能发送测试邮件。',
  challenge_expired: '认证提示已更新，请使用当前提示。',
  invalid_answer: '请输入六位数字验证码。',
  invalid_request: '填写内容有误，请检查必填项、邮箱和类别。',
  invalid_port: '端口号必须在 1 到 65535 之间。',
  invalid_vpn_ip: '备用网关 IP 格式不正确。',
  unknown_configuration_key: '配置文件包含未知字段，请检查 config.json。',
  local_mode_requires_loopback: '本机模式只允许绑定环回地址。',
  password_required: '新增账号需要学校密码。',
  stop_timeout: '账号尚未停止，请稍后查看。',
  configuration_or_state_invalid: '配置或本地状态异常，请检查数据目录。',
  restart_exhausted: '账号连续异常退出，请检查后手动启动。',
  authentication_rejected: '学校拒绝了账号或密码，请核对配置。',
  violation_restricted: '学校提示当前账号因违约暂无法预约，任务已停止；请待限制解除后重新启动。',
  credentials_missing: '账号缺少学校密码，请编辑账号补充密码。',
  ocr_unavailable: '验证码识别不可用，请检查服务器依赖。',
  unexpected_origin: '请求来源被拒绝，请通过配置的地址访问管理台。',
  state_invalid: '本地状态来自旧版本，无法读取；请删除该账号旧数据后重新添加。',
  service_stopping: '服务正在停止，请稍后重试。',
  state_in_use: '账号正由其他进程占用，请先停止占用进程后再操作。',
};

let admin = null;
let metadata = null;
let records = [];
let selected = null;
let creating = false;
let dirty = false;
let saving = false;
let draftFor = '';
let draftRevision = 0;
let refreshTimer;
let refreshVersion = 0;
let confirmResolve = null;
let lastConnectionState = 'init';
const busyActions = new Set();

/* 弹框只在用户主动关闭后保持安静；切回该账号时清空记录，弹框会再次出现。 */
const dismissedChallenges = new Map();
let challengeShownKey = '';
let challengeBusy = false;
let pendingSmsStatusAccount = '';
/* 点“发送短信”会消耗当前提示并由后端重新弹出一条新提示；短暂保留弹框避免闪烁。 */
let challengeGrace = { id: '', until: 0 };

const sectionCache = { runlog: null, responses: null, activities: null, mine: null };
const accountCards = new Map();

function node(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined) el.textContent = text;
  return el;
}

function timestamp(value) {
  return value ? DATE_TIME_FMT.format(value * 1000) : '暂无';
}

function clockTime(value) {
  return numberOrNull(value) === null ? '暂无' : CLOCK_FMT.format(value * 1000);
}

function category(value) {
  return (value || '类别未知')
    .replace('人文与科学素养系列讲座_', '')
    .replace('人文与科学素养系列讲座-', '');
}

function total(values) {
  return values ? Object.values(values).reduce((a, b) => a + b, 0) : null;
}

function numberOrNull(value) {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function current() {
  return creating ? null : records.find(account => account.id === selected);
}

function attention(account) {
  return !!(account.challenge || (account.error && account.error !== 'restarting') || account.status === 'invalid');
}

function phase(account) {
  if (account.external_running) return '其他进程占用中';
  if (account.stopping) return '正在停止';
  if (account.deleting) return '待完成删除';
  if (account.challenge) return '需要认证';
  if (account.error === 'restarting') return '稍后自动重启';
  if (account.running) return phases[account.health?.phase] || '运行中';
  if (account.status === 'done') return '参考目标已达成';
  if (account.status === 'invalid') return '状态异常';
  if (account.error) return '需要关注';
  return '已停止';
}

const HAS_POPOVER = Object.hasOwn(HTMLElement.prototype, 'popover');
const HAS_ARIA_NOTIFY = typeof document.ariaNotify === 'function';
if (HAS_ARIA_NOTIFY) {
  $('toast-message').removeAttribute('role');
  $('toast-message').removeAttribute('aria-live');
}
let toastTimer = null;
let toastPriorFocus = null;
let toastHovered = false;
let toastFocused = false;
let toastRestoreFocus = false;

function isToastOpen() {
  const box = $('toast');
  return HAS_POPOVER ? box.matches(':popover-open') : box.dataset.open === 'true';
}

function hideToast() {
  clearTimeout(toastTimer);
  toastTimer = null;
  toastHovered = false;
  toastFocused = false;
  const box = $('toast');
  const focusInside = box.contains(document.activeElement);
  if (HAS_POPOVER && isToastOpen()) box.hidePopover();
  delete box.dataset.open;
  const prior = toastPriorFocus;
  toastPriorFocus = null;
  if (focusInside && prior?.isConnected && typeof prior.focus === 'function') prior.focus();
}

function scheduleToastHide() {
  clearTimeout(toastTimer);
  if (!isToastOpen() || toastHovered || toastFocused) return;
  toastTimer = setTimeout(hideToast, 5500);
}

function toast(text) {
  if ($('challenge-dialog')?.open || $('confirm-dialog')?.open || $('settings-dialog')?.open) return;
  const box = $('toast');
  if (!isToastOpen()) {
    toastPriorFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  }
  $('toast-message').textContent = text;
  if (HAS_POPOVER) {
    if (!isToastOpen()) box.showPopover();
  } else {
    box.dataset.open = 'true';
  }
  if (HAS_ARIA_NOTIFY) document.ariaNotify(text);
  scheduleToastHide();
}

$('toast').addEventListener('mouseenter', () => {
  toastHovered = true;
  clearTimeout(toastTimer);
});
$('toast').addEventListener('mouseleave', () => {
  toastHovered = false;
  scheduleToastHide();
});
$('toast').addEventListener('focusin', () => {
  toastFocused = true;
  clearTimeout(toastTimer);
});
$('toast').addEventListener('focusout', event => {
  if (!$('toast').contains(event.relatedTarget)) {
    toastFocused = false;
    scheduleToastHide();
  }
});
$('toast').addEventListener('beforetoggle', event => {
  if (event.newState === 'closed') toastRestoreFocus = $('toast').contains(document.activeElement);
});
$('toast').addEventListener('toggle', event => {
  if (event.newState === 'closed') {
    clearTimeout(toastTimer);
    toastTimer = null;
    toastHovered = false;
    toastFocused = false;
    delete $('toast').dataset.open;
    const prior = toastPriorFocus;
    toastPriorFocus = null;
    if (toastRestoreFocus && prior?.isConnected && typeof prior.focus === 'function') prior.focus();
    toastRestoreFocus = false;
  }
});
$('toast-close').addEventListener('click', () => {
  if (!HAS_POPOVER) hideToast();
});

/* ---------- 通用对话框 ---------- */

function confirmChoice(message) {
  if (confirmResolve) return Promise.resolve(false);
  $('confirm-message').textContent = message;
  $('confirm-dialog').returnValue = '';
  $('confirm-dialog').showModal();
  const { promise, resolve } = Promise.withResolvers();
  confirmResolve = resolve;
  return promise;
}
$('confirm-dialog').addEventListener('cancel', () => { $('confirm-dialog').returnValue = 'no'; });
$('confirm-dialog').addEventListener('close', () => {
  const dialog = $('confirm-dialog');
  const accepted = dialog.returnValue === 'yes';
  dialog.returnValue = '';
  const resolve = confirmResolve;
  confirmResolve = null;
  resolve?.(accepted);
});

/* ---------- HTTP ---------- */

function requestFailed(message, code, status) {
  const error = new Error(message);
  error.code = code;
  error.status = status;
  return error;
}

function apiTimeoutMs(path, method) {
  if (method === 'GET') return 8000;
  if (path.endsWith('/test-mail')) return 30000;
  if (method === 'DELETE' || method === 'PUT' || path.endsWith('/stop')) return 70000;
  return 15000;
}

async function api(path, method = 'GET', data) {
  const headers = method === 'GET' ? {} : { 'Content-Type': 'application/json', 'X-CSRF-Token': admin?.csrf ?? '' };
  const signal = AbortSignal.timeout(apiTimeoutMs(path, method));
  let response;
  try {
    response = await fetch('/api/' + path, {
      method, headers, cache: 'no-store',
      signal,
      body: method === 'GET' ? undefined : JSON.stringify(data ?? {}),
    });
  } catch {
    throw requestFailed('网络连接中断，请稍后重试。', 'network_failed', 0);
  }
  let body;
  try {
    body = await response.json();
  } catch {
    if (response.ok) throw requestFailed('网络连接中断，请稍后重试。', 'network_failed', 0);
    body = { detail: 'request_failed' };
  }
  if (!response.ok) {
    // Account polling checks its request version before applying authentication failures.
    if (response.status === 401 && path !== 'login' && !(path === 'accounts' && method === 'GET')) {
      const code = typeof body?.detail === 'string' ? body.detail : 'authentication_required';
      showLogin(errors[code] || errors.authentication_required, code);
    }
    const detail = typeof body?.detail === 'string' ? body.detail : '';
    const message = errors[detail] || (detail.startsWith('mail_')
      ? '邮件发送失败，请检查配置或网络。'
      : detail === 'request_failed' ? '请求未完成，请稍后重试。' : '操作未完成，请稍后重试。');
    throw requestFailed(message, detail, response.status);
  }
  return body;
}

/* ---------- 账号表单 ---------- */

function buildChoices() {
  [['category-options', metadata.categories, 'categories'], ['campus-options', metadata.campuses, 'campuses']].forEach(([containerId, values, name]) => {
    $(containerId).replaceChildren();
    values.forEach((value, index) => {
      const item = node('div', 'check-item');
      const id = `choice-${name}-${index}`;
      const input = node('input');
      input.type = 'checkbox';
      input.id = id;
      input.name = name;
      input.value = value;
      const label = node('label');
      label.htmlFor = id;
      label.textContent = category(value);
      item.append(input, label);
      $(containerId).append(item);
    });
  });
}

function setupCredentialField(id) {
  const input = $(id);
  const row = input.parentElement;
  const status = row.querySelector('[data-saved]');
  const replace = row.querySelector('[data-replace]');
  const reveal = row.querySelector('[data-reveal]');

  function setVisible(visible) {
    input.type = visible ? 'text' : 'password';
    reveal.setAttribute('aria-pressed', String(visible));
  }

  function reset(saved) {
    input.value = '';
    setVisible(false);
    input.hidden = reveal.hidden = saved;
    status.hidden = replace.hidden = !saved;
  }

  replace.addEventListener('click', () => {
    reset(false);
    input.focus();
  });
  reveal.addEventListener('click', () => setVisible(input.type === 'password'));
  return reset;
}

const resetAccountPassword = setupCredentialField('account-password');
const resetSmtpPassword = setupCredentialField('settings-smtp-password');

function populateForm(account) {
  const form = $('account-form');
  form.reset();
  dirty = false;
  draftFor = account?.id ?? 'new';
  draftRevision = account?.revision ?? 0;
  ['name', 'username', 'recipient'].forEach(key => { form.elements[key].value = account?.[key] ?? ''; });
  form.elements.username.readOnly = !!account;
  form.elements.password.required = !account;
  resetAccountPassword(Boolean(account));
  const options = account?.options ?? { online: true, offline: true, categories: metadata.categories, campuses: [] };
  ['online', 'offline'].forEach(key => { form.elements[key].checked = !!options[key]; });
  form.querySelectorAll('[name=categories]').forEach(el => { el.checked = options.categories.includes(el.value); });
  form.querySelectorAll('[name=campuses]').forEach(el => { el.checked = options.campuses.includes(el.value); });
  $('form-error').textContent = '';
  $('reload-config').hidden = true;
}

function renderConfig() {
  const account = current();
  $('config-target').textContent = account ? `账号：${account.name}` : creating ? '新增账号' : '选择账号';
  const context = account?.id ?? (dirty ? draftFor : 'new');
  if (draftFor !== context || (!dirty && draftRevision !== (account?.revision ?? 0))) populateForm(account);
  const disabled = saving || !!account && (account.external_running || account.stopping || account.deleting);
  for (const el of $('account-form').elements) el.disabled = disabled;
  $('draft-state').textContent = dirty ? '有未保存的修改' : account ? '保存后安全生效' : '保存后手动启动';
}

/* ---------- 账号选择 ---------- */

async function selectAccount(identifier) {
  if (saving) { toast('正在保存，请稍候。'); return; }
  if (identifier === selected && !creating) return;
  if (dirty && !await confirmChoice('此账号有未保存的修改，放弃这些修改并切换？')) return;
  selected = identifier;
  creating = identifier === null;
  draftFor = '';
  dirty = false;
  /* 切回需要认证的账号时重新弹框：清掉上一次“暂时关闭”的记录。 */
  if (identifier) dismissedChallenges.delete(identifier);
  challengeGrace = { id: '', until: 0 };
  render();
}
$('add-account').addEventListener('click', () => selectAccount(null));

/* ---------- 渲染 ---------- */

function render() {
  $('total-count').textContent = records.length;
  $('running-count').textContent = records.filter(account => account.running).length;
  $('attention-count').textContent = records.filter(attention).length;
  renderAccounts();
  renderRuntime();
  renderRunLog();
  renderResponses();
  renderActivities();
  renderMyActivities();
  renderConfig();
  syncChallenge();
}

function createAccountCard(id) {
  const button = node('button', 'account-card');
  button.type = 'button';
  button.dataset.account = id;
  button.addEventListener('click', () => selectAccount(id));

  const avatar = node('span', 'account-avatar');
  avatar.setAttribute('aria-hidden', 'true');
  const badge = node('span', 'badge');
  const top = node('span', 'card-top');
  top.append(avatar, badge);

  const check = node('span', 'card-check', '✓');
  check.setAttribute('aria-hidden', 'true');
  const name = node('span');
  const title = node('span', 'card-name');
  title.append(check, name);
  const identity = node('span', 'identity');
  const progress = node('strong');
  const bottom = node('span', 'card-bottom');
  bottom.append(progress, document.createTextNode('/ 8 已预约'));
  button.append(top, title, identity, bottom);

  const view = { button, avatar, badge, name, check, identity, progress };
  accountCards.set(id, view);
  return view;
}

function renderAccounts() {
  const grid = $('account-grid');
  const add = $('add-account');
  const focused = document.activeElement;
  const hadFocus = focused?.parentElement === grid;
  const ids = new Set(records.map(account => account.id));
  for (const [id, view] of accountCards) {
    if (!ids.has(id)) {
      view.button.remove();
      accountCards.delete(id);
    }
  }

  let next = grid.firstElementChild;
  for (const account of records) {
    const { button, avatar, badge, name, check, identity, progress } =
      accountCards.get(account.id) ?? createAccountCard(account.id);
    const isSelected = !creating && account.id === selected;
    button.setAttribute('aria-pressed', String(isSelected));
    check.hidden = !isSelected;
    avatar.textContent = account.name.slice(0, 1);
    badge.className = 'badge ' + (attention(account) ? 'attention' : account.running ? 'running' : '');
    badge.textContent = phase(account);
    name.textContent = account.name;
    identity.textContent = '账号 · 尾号 ' + account.username.slice(-4);
    progress.textContent = total(account.health?.progress?.reserved) ?? '—';

    if (button !== next) {
      if (button.parentElement === grid && typeof grid.moveBefore === 'function') {
        grid.moveBefore(button, next);
      } else {
        grid.insertBefore(button, next);
      }
    }
    next = button.nextElementSibling;
  }
  add.setAttribute('aria-pressed', String(creating));
  if (hadFocus && document.activeElement !== focused) {
    const target = focused.isConnected ? focused : accountCards.get(selected)?.button ?? add;
    target.focus();
  }
}

function renderRuntime() {
  const account = current();
  const health = account?.health ?? {};
  const progress = health.progress;
  const heading = account?.name ?? (dirty && !creating ? '账号已删除' : '新增账号');
  $('detail-name').textContent = heading;
  if (!$('dashboard').hidden) document.title = `${heading} · ${APP_TITLE}`;
  $('detail-sub').textContent = account ? `账号 · 尾号 ${account.username.slice(-4)}` : '选择账号查看运行状态';
  $('detail-state').textContent = account ? phase(account) : '等待配置';
  $('detail-state').className = 'badge ' + (account && attention(account) ? 'attention' : account?.running ? 'running' : '');
  $('runtime-detail').hidden = !account;
  $('area-shortcuts').hidden = !account;

  const reserved = account ? total(progress?.reserved) : null;
  $('completed-count').textContent = reserved ?? '—';
  $('goal-progress').value = reserved ?? 0;
  $('planned-count').textContent = account
    ? '参考目标：' + (progress ? (progress.complete ? '已达成（继续预约）' : '未达成') : '未知')
    : '参考目标：未知';
  $('goal-progress').setAttribute('aria-valuetext', account && progress
    ? `已预约 ${reserved} 场，参考目标 8 场`
    : '进度未知');

  $('category-progress').replaceChildren();
  if (account && metadata) {
    metadata.categories.slice(0, 3).forEach(value => {
      const covered = progress ? !progress.missing.includes(value) : false;
      $('category-progress').append(node('span', 'category-tag' + (covered ? ' covered' : ''),
        category(value) + (progress ? (covered ? ' · 已覆盖' : ' · 待补齐') : '')));
    });
  }

  $('last-query').textContent = timestamp(health.last_query_at);
  $('next-check').textContent = timestamp(health.next_check_at);
  $('candidate-count').textContent = health.candidate_count ?? '未知';
  $('mail-state').textContent = !account?.mail_enabled ? '未启用' : ({
    accepted: 'SMTP 已接受', failed: '最近发送失败', sending: '正在发送', ready: '已配置', disabled: '未启用',
  }[health.mail_status] ?? '尚未发送');

  const errorActive = health.last_error_active === true;
  $('account-error').textContent = account?.status === 'invalid'
    ? errors.state_invalid
    : account?.error && account.error !== 'restarting'
      ? (errors[account.error] || '账号运行异常，请检查服务器。')
      : errorActive ? '最近错误：' + health.last_error : '';

  let hint = '';
  if (account?.status === 'invalid') hint = '本地状态无法读取；请按升级说明清理该账号旧数据后重新添加，学校已有预约不会取消。';
  else if (account?.external_running) hint = '该账号状态正被其他进程占用，网页暂不能启动、停止或删除。';
  else if (account?.stopping) hint = '正在停止账号，请稍候。';
  else if (account?.deleting) hint = '账号正在清理，请稍候。';
  else if (account?.error === 'restarting') hint = '账号意外退出，将在数秒后自动重启。';
  else if (account?.status === 'done') hint = '参考目标已达成，账号仍会按规则继续运行。';
  $('account-hint').textContent = hint;

  const busy = name => !!account && busyActions.has(`${account.id}:${name}`);
  const deleting = busy('delete');
  $('start-button').disabled = !account || account.supervisor_healthy === false || account.running
    || account.desired || account.deleting || deleting || busy('start');
  $('stop-button').disabled = !account || account.external_running || (!account.running && !account.desired)
    || account.stopping || deleting || busy('stop');
  $('test-mail-button').disabled = !account?.mail_enabled || deleting || busy('test-mail');
  $('delete-button').disabled = !account || Boolean(account.external_running) || Boolean(account.stopping) || deleting;
}

/* ---------- 运行记录 ---------- */

function renderRunLog() {
  const account = current();
  const entries = Array.isArray(account?.run_log) ? account.run_log : [];
  const latest = entries[entries.length - 1];
  $('runlog-count').textContent = entries.length;
  $('runlog-sync').textContent = !account
    ? '选择或新增账号后显示运行记录。'
    : `${entries.length ? `最近 ${entries.length} 条` : '暂无记录'} · 最新 ${timestamp(latest?.at)}${account.running ? '' : ' · 账号未运行'}`;
  $('run-log-empty').hidden = entries.length > 0;
  $('run-log-empty').textContent = account
    ? '暂无运行记录。启动账号后会显示任务、认证、提交结果和错误摘要。'
    : '选择或新增账号后显示运行记录。';

  const signature = account ? JSON.stringify(entries) : 'none';
  if (sectionCache.runlog === signature) return;
  sectionCache.runlog = signature;
  $('run-log').replaceChildren();
  entries.toReversed().forEach(entry => $('run-log').append(runLogItem(entry)));
}

function runLogItem(entry) {
  const item = node('li', 'run-entry');
  const top = node('div', 'run-top');
  top.append(node('time', 'run-time', timestamp(entry.at)));
  const kind = entry.kind ?? '';
  const style = kind === 'submission' && entry.outcome === 'success' ? 'success' : runKindClasses[kind] ?? '';
  top.append(node('span', 'run-kind ' + style, runKindLabels[kind] ?? kind ?? '事件'));
  item.append(top);
  if (typeof entry.message === 'string' && entry.message) item.append(node('p', 'run-message', entry.message));
  const meta = node('p', 'run-meta');
  if (typeof entry.endpoint === 'string' && entry.endpoint) meta.append(node('span', 'run-chip', entry.endpoint));
  if (numberOrNull(entry.http_status) !== null) meta.append(node('span', 'run-chip', 'HTTP ' + entry.http_status));
  if (typeof entry.outcome === 'string' && entry.outcome) {
    meta.append(node('span', 'run-chip', outcomeLabels[entry.outcome] ?? entry.outcome));
  }
  if (entry.request_not_sent === true) meta.append(node('span', 'run-chip warn', '请求未发出'));
  if (meta.childNodes.length) item.append(meta);
  return item;
}

/* ---------- 四接口最新响应 ---------- */

/* 展开状态保存在已渲染的 <details> 上：2 秒刷新只更新正文与滚动位置，
   不重建、不折叠、不回到顶部；账号切换时清空这些视图，按新账号重置。 */
const responseViews = new Map();
let responseAccount = '';

function responseSignature(reply) {
  return reply
    ? [reply.at ?? '', reply.http_status ?? '', reply.body_complete === false ? '0' : '1'].join('|')
    : 'none';
}

function responseSlot(endpoint) {
  let view = responseViews.get(endpoint);
  if (view) return view;
  const slot = node('div', 'response-slot');
  slot.dataset.endpoint = endpoint;
  const missing = node('p', 'response-missing', `${ENDPOINT_LABELS[endpoint]} · ${endpoint} · 暂无响应`);
  slot.append(missing);
  $('school-responses').append(slot);
  view = {
    slot, missing, details: null, meta: null, body: null, code: null, image: null,
    reply: null, signature: '', pending: false,
  };
  responseViews.set(endpoint, view);
  return view;
}

function fillResponseBody(view) {
  if (!view.reply || !view.code) return;
  try {
    view.code.textContent = JSON.stringify(view.reply.body, null, 2);
  } catch {
    view.code.textContent = '响应体无法显示。';
  }
  view.pending = false;
}

function responseDetails(view, endpoint) {
  if (view.details) return view.details;
  const details = node('details', 'response-details');
  details.dataset.endpoint = endpoint;
  const summary = node('summary', 'response-summary');
  summary.append(node('span', 'response-name', ENDPOINT_LABELS[endpoint]),
    node('span', 'response-endpoint', endpoint));
  const meta = node('p', 'response-meta small muted');
  const image = node('img', 'captcha-preview');
  image.alt = '预约验证码图片';
  image.width = 120;
  image.height = 44;
  image.hidden = true;
  const body = node('pre', 'response-body');
  body.tabIndex = 0;
  body.setAttribute('role', 'region');
  body.setAttribute('aria-label', `${ENDPOINT_LABELS[endpoint]} JSON 响应`);
  const code = node('code');
  body.append(code);
  details.append(summary, meta, image, body);
  details.addEventListener('toggle', () => {
    if (details.open && view.pending) fillResponseBody(view);
  });
  view.details = details;
  view.meta = meta;
  view.image = image;
  view.body = body;
  view.code = code;
  view.pending = false;
  view.slot.replaceChildren(details);
  return details;
}

function updateResponse(endpoint, reply) {
  const view = responseSlot(endpoint);
  const available = !!reply && typeof reply === 'object' && 'body' in reply;
  if (!available) {
    if (view.details) view.details.remove();
    view.details = null;
    view.meta = null;
    view.image = null;
    view.body = null;
    view.code = null;
    view.reply = null;
    view.signature = '';
    view.pending = false;
    view.missing.hidden = false;
    view.slot.replaceChildren(view.missing);
    return;
  }
  const signature = responseSignature(reply);
  if (view.signature === signature) return;
  view.signature = signature;
  view.reply = reply;
  const details = responseDetails(view, endpoint);
  const scrollTop = view.body.scrollTop;
  view.meta.textContent = `${timestamp(reply.at)} · HTTP ${reply.http_status ?? '—'}${reply.body_complete === false ? ' · 响应体未收全' : ''}`;
  const dataUrl = endpoint === 'vcode.do' ? findDataUrl(reply.body) : null;
  if (dataUrl) {
    view.image.hidden = false;
    if (view.image.getAttribute('src') !== dataUrl) view.image.src = dataUrl;
  } else {
    view.image.hidden = true;
    view.image.removeAttribute('src');
  }
  if (details.open) {
    fillResponseBody(view);
    view.body.scrollTop = scrollTop;
  } else {
    view.pending = true;
  }
}

function captureResponseScroll() {
  const outer = $('responses-body');
  const positions = new Map();
  responseViews.forEach((view, endpoint) => {
    if (view.body) positions.set(endpoint, view.body.scrollTop);
  });
  return { outer: outer ? outer.scrollTop : 0, positions };
}

function restoreResponseScroll(scroll) {
  const outer = $('responses-body');
  if (outer) outer.scrollTop = scroll.outer;
  scroll.positions.forEach((top, endpoint) => {
    const body = responseViews.get(endpoint)?.body;
    if (body) body.scrollTop = top;
  });
}

function renderResponses() {
  const account = current();
  const responses = account && typeof account.school_responses === 'object' && account.school_responses
    ? account.school_responses : {};
  const accountKey = account?.id ?? 'none';

  if (accountKey !== responseAccount) {
    responseAccount = accountKey;
    responseViews.clear();
    $('school-responses').replaceChildren();
    sectionCache.responses = null;
  }

  const present = SCHOOL_ENDPOINTS.some(endpoint => responses[endpoint]);
  $('responses-empty').hidden = present;
  $('responses-empty').textContent = account
    ? '暂无接口响应。账号成功请求后会显示四个接口各自最近一笔正文。'
    : '选择或新增账号后显示接口响应。';

  const latest = SCHOOL_ENDPOINTS
    .map(endpoint => numberOrNull(responses[endpoint]?.at))
    .filter(value => value !== null);
  $('responses-updated').textContent = latest.length ? '已更新 ' + clockTime(Math.max(...latest)) : '';

  const signature = accountKey + '|' + SCHOOL_ENDPOINTS
    .map(endpoint => endpoint + ':' + responseSignature(responses[endpoint]))
    .join(',');
  if (sectionCache.responses === signature) return;
  sectionCache.responses = signature;

  const scroll = captureResponseScroll();
  SCHOOL_ENDPOINTS.forEach(endpoint => updateResponse(endpoint, responses[endpoint]));
  restoreResponseScroll(scroll);
}

/* 验证码接口的正文里可能带 data:image/... 的图片，保留常见位图并在确认后仍可展开原始 JSON。 */
function findDataUrl(value, depth = 0) {
  if (typeof value === 'string') return /^data:image\/(?:png|jpeg|gif|webp);base64,/i.test(value) ? value : null;
  if (!value || typeof value !== 'object' || depth > 3) return null;
  for (const key of Object.keys(value)) {
    const found = findDataUrl(value[key], depth + 1);
    if (found) return found;
  }
  return null;
}

/* ---------- 活动（只读） ---------- */

function activityCard(row) {
  const status = availabilityLabels[row.availability] ?? '状态未知';
  const card = node('article', 'activity-card');
  const head = node('div', 'activity-card-head');
  head.append(node('h3', 'activity-title', row.title || '未提供标题'));
  head.append(node('span', 'status-tag ' + statusClass(row.availability), status));
  card.append(head);

  const tags = node('div', 'tag-row');
  tags.append(node('span', 'tag', category(row.category)));
  tags.append(node('span', 'tag', row.online === true ? '线上' : row.online === false ? '线下' : '方式未知'));
  if (row.reserved === true || row.availability === 'already_reserved') tags.append(node('span', 'tag reserved', '本人已约'));
  card.append(tags);

  card.append(metaRow('活动时间', `${timestamp(row.start)} — ${timestamp(row.end)}`));
  card.append(metaRow('地点', row.location || '未提供'));
  card.append(metaRow('预约窗口', row.reservation_start
    ? `${timestamp(row.reservation_start)} — ${timestamp(row.reservation_end)}` : '未提供'));
  card.append(metaRow('名额', capacityText(row)));
  return card;
}

function statusClass(availability) {
  if (availability === 'candidate') return 'ok';
  if (availability === 'already_reserved') return 'reserved';
  if (availability === 'capacity_full' || availability === 'invalid_activity_time') return 'warn';
  return '';
}

function capacityText(row) {
  const taken = numberOrNull(row.taken);
  const capacity = numberOrNull(row.capacity);
  const remaining = numberOrNull(row.remaining);
  if (capacity !== null && capacity > 0) {
    const parts = [`${taken ?? 0}/${capacity}`];
    if (remaining !== null) parts.push(`剩余 ${Math.max(0, remaining)}`);
    return parts.join(' · ');
  }
  return '开放后公布';
}

function metaRow(label, value) {
  const line = node('p', 'activity-meta');
  line.append(node('span', 'meta-label', label), node('span', 'meta-value', value));
  return line;
}

function renderActivities() {
  const account = current();
  const snapshot = account?.activities && typeof account.activities === 'object' ? account.activities : null;
  const rows = Array.isArray(snapshot?.rows) ? snapshot.rows : [];
  const list = $('activity-list');

  $('activities-count').textContent = snapshot ? rows.length : '—';
  $('activities-sync').textContent = !account
    ? '选择或新增账号后显示活动列表。'
    : snapshot
      ? `共 ${rows.length} 条 · 同步于 ${timestamp(snapshot.at)}${account.running ? '' : ' · 账号未运行'}`
      : '尚未同步活动列表。';
  $('activities-empty').hidden = rows.length > 0;
  $('activities-empty').textContent = !account
    ? '选择或新增账号后显示活动列表。'
    : snapshot ? '最近一次同步没有活动。' : '暂无活动快照。账号启动并成功查询学校活动列表后显示。';

  const signature = account ? `${account.id}|${snapshot?.at ?? 'null'}|${rows.length}` : 'none';
  if (sectionCache.activities === signature) return;
  sectionCache.activities = signature;
  list.replaceChildren();
  rows.forEach(row => list.append(activityCard(row)));
}

/* ---------- 我的活动（只读） ---------- */

function reservationCard(row) {
  const status = row.status ?? 'unknown';
  const card = node('article', 'activity-card');
  const head = node('div', 'activity-card-head');
  head.append(node('h3', 'activity-title', row.title || '未提供标题'));
  head.append(node('span', 'status-tag ' + reservationStatusClass(status), reservationLabels[status] ?? status));
  card.append(head);

  const tags = node('div', 'tag-row');
  tags.append(node('span', 'tag', category(row.category)));
  tags.append(node('span', 'tag', row.online === true ? '线上' : row.online === false ? '线下' : '方式未知'));
  if (row.counted === true) tags.append(node('span', 'tag counted', '计入参考目标'));
  else if (row.counted === false) tags.append(node('span', 'tag', '不计入参考目标'));
  else tags.append(node('span', 'tag', '计入情况未知'));
  card.append(tags);

  card.append(metaRow('活动时间', `${timestamp(row.start)} — ${timestamp(row.end)}`));
  card.append(metaRow('地点', row.location || '未提供'));
  return card;
}

function reservationStatusClass(status) {
  if (status === 'reserved') return 'ok';
  if (status === 'violation') return 'danger';
  if (status === 'cancelled') return 'muted';
  return '';
}

function renderMyActivities() {
  const account = current();
  const snapshot = account?.my_activities && typeof account.my_activities === 'object' ? account.my_activities : null;
  const rows = Array.isArray(snapshot?.rows) ? snapshot.rows : [];
  const list = $('my-activity-list');

  const counts = { reserved: 0, cancelled: 0, violation: 0, unknown: 0 };
  rows.forEach(row => { counts[row.status in counts ? row.status : 'unknown'] += 1; });
  const summary = `已预约 ${counts.reserved} · 已取消 ${counts.cancelled} · 违约 ${counts.violation}`;

  $('mine-count').textContent = snapshot ? rows.length : '—';
  $('mine-sync').textContent = !account
    ? '选择或新增账号后显示我的活动。'
    : snapshot
      ? `共 ${rows.length} 条 · ${summary} · 同步于 ${timestamp(snapshot.at)}${account.running ? '' : ' · 账号未运行'}`
      : '尚未同步我的活动。';
  $('mine-empty').hidden = rows.length > 0;
  $('mine-empty').textContent = !account
    ? '选择或新增账号后显示我的活动。'
    : snapshot ? '最近一次同步没有我的活动记录。' : '暂无我的活动快照。账号启动并成功查询学校数据后显示。';

  const signature = account ? `${account.id}|${snapshot?.at ?? 'null'}|${rows.length}` : 'none';
  if (sectionCache.mine === signature) return;
  sectionCache.mine = signature;
  list.replaceChildren();
  rows.forEach(row => list.append(reservationCard(row)));
}

/* ---------- 短信认证弹框 ---------- */

function syncChallenge() {
  const dialog = $('challenge-dialog');
  const account = current();
  const challenge = account?.challenge ?? null;
  const note = $('challenge-note');
  note.hidden = !challenge;
  if (challenge) $('challenge-note-label').textContent = challenge.label || '账号需要人工认证。';

  const grace = !!account && challengeGrace.id === account.id && Date.now() < challengeGrace.until;
  if (!account || (!challenge && !grace) || $('dashboard').hidden) {
    if (dialog.open) closeChallengeDialog();
    return;
  }
  if (!challenge) return;
  if (dismissedChallenges.get(account.id) !== challenge.id) dismissedChallenges.delete(account.id);
  if (dismissedChallenges.get(account.id) === challenge.id) {
    if (dialog.open) closeChallengeDialog();
    return;
  }
  if ($('confirm-dialog').open || $('settings-dialog').open) return;
  fillChallenge(account, challenge);
  if (!dialog.open) {
    dialog.showModal();
    if (challenge.kind === 'sms') $('sms-code').focus();
    else $('answer-button').focus();
  }
}

function fillChallenge(account, challenge) {
  const key = account.id + ':' + challenge.id;
  if (challengeShownKey === key) return;
  challengeShownKey = key;
  $('sms-code').value = '';
  $('sms-code').removeAttribute('aria-invalid');
  $('challenge-error').textContent = '';
  const sms = challenge.kind === 'sms';
  if (pendingSmsStatusAccount === account.id && sms) {
    pendingSmsStatusAccount = '';
  } else {
    pendingSmsStatusAccount = '';
    $('challenge-status').textContent = '';
  }
  $('challenge-label').textContent = challenge.label || (sms ? '请输入手机收到的六位短信验证码。' : '');
  $('send-sms').hidden = !sms;
  $('sms-field').hidden = !sms;
  $('sms-code').required = sms;
  $('answer-button').textContent = sms ? '验证并继续' : '已处理，重新检查';
  setChallengeBusy(false);
}

function setChallengeBusy(busy) {
  challengeBusy = busy;
  $('send-sms').disabled = busy;
  $('sms-code').disabled = busy;
  $('answer-button').disabled = busy;
}

function closeChallengeDialog() {
  const dialog = $('challenge-dialog');
  if (dialog.open) dialog.close();
  challengeShownKey = '';
  pendingSmsStatusAccount = '';
  $('challenge-status').textContent = '';
  $('sms-code').removeAttribute('aria-invalid');
}

function dismissChallenge() {
  const account = current();
  if (account?.challenge) dismissedChallenges.set(account.id, account.challenge.id);
  challengeGrace = { id: '', until: 0 };
  closeChallengeDialog();
}

function challengeError(error) {
  pendingSmsStatusAccount = '';
  $('challenge-status').textContent = '';
  $('challenge-error').textContent = error.code === 'challenge_expired'
    ? '认证提示已更新，正在刷新，请使用新的提示。'
    : error.message;
  if (error.code === 'challenge_expired') refresh();
}

async function requestSms() {
  const account = current();
  const challenge = account?.challenge;
  if (!account || !challenge || challengeBusy) return;
  $('challenge-error').textContent = '';
  $('challenge-status').textContent = '';
  pendingSmsStatusAccount = '';
  setChallengeBusy(true);
  try {
    try {
      await api(`accounts/${account.id}/send-sms`, 'POST');
    } catch (error) {
      /* 兼容只提供 /answer 接口的后端：'send' 表示请求发送短信。 */
      if (error.status !== 404 && error.status !== 405) throw error;
      await api(`accounts/${account.id}/answer`, 'POST', { challenge: challenge.id, answer: 'send' });
    }
    pendingSmsStatusAccount = account.id;
    $('challenge-status').textContent = '已请求发送短信，请查看手机。';
    challengeGrace = { id: account.id, until: Date.now() + 10000 };
    await refresh();
  } catch (error) {
    challengeError(error);
  } finally {
    setChallengeBusy(false);
  }
}

async function submitChallenge() {
  const account = current();
  const challenge = account?.challenge;
  if (!account || !challenge || challengeBusy) return;
  const sms = challenge.kind === 'sms';
  const value = sms ? $('sms-code').value.trim() : '';
  if (sms && !/^[0-9]{6}$/.test(value)) {
    $('challenge-error').textContent = '请输入六位数字验证码。';
    $('sms-code').setAttribute('aria-invalid', 'true');
    $('sms-code').focus();
    return;
  }
  $('sms-code').removeAttribute('aria-invalid');
  $('challenge-error').textContent = '';
  $('challenge-status').textContent = '';
  pendingSmsStatusAccount = '';
  setChallengeBusy(true);
  try {
    await api(`accounts/${account.id}/answer`, 'POST', { challenge: challenge.id, answer: value });
    dismissedChallenges.set(account.id, challenge.id);
    challengeGrace = { id: '', until: 0 };
    closeChallengeDialog();
    toast(sms ? '认证信息已提交。' : '已标记处理，正在重新检查。');
    await refresh();
  } catch (error) {
    challengeError(error);
  } finally {
    setChallengeBusy(false);
  }
}

$('send-sms').addEventListener('click', requestSms);
$('challenge-form').addEventListener('submit', event => { event.preventDefault(); submitChallenge(); });
$('challenge-close').addEventListener('click', dismissChallenge);
$('challenge-dialog').addEventListener('cancel', event => { event.preventDefault(); dismissChallenge(); });
$('open-challenge').addEventListener('click', () => {
  const account = current();
  if (!account?.challenge) return;
  dismissedChallenges.delete(account.id);
  challengeGrace = { id: '', until: 0 };
  challengeShownKey = '';
  syncChallenge();
});
$('sms-code').addEventListener('input', event => {
  const input = event.currentTarget;
  input.value = input.value.replace(/\D/g, '').slice(0, 6);
  if (input.getAttribute('aria-invalid') === 'true' && (/^[0-9]{6}$/.test(input.value) || !input.value)) {
    input.removeAttribute('aria-invalid');
    $('challenge-error').textContent = '';
  }
});

/* ---------- 登录与轮询 ---------- */

function resetWorkspace() {
  hideToast();
  if ($('challenge-dialog').open) closeChallengeDialog();
  if ($('settings-dialog').open) $('settings-dialog').close();
  if ($('confirm-dialog').open) $('confirm-dialog').close('no');
  records = [];
  for (const { button } of accountCards.values()) button.remove();
  accountCards.clear();
  busyActions.clear();
  selected = null;
  creating = false;
  dirty = false;
  draftFor = '';
  resetAccountPassword(false);
  lastConnectionState = 'init';
  $('connection-alert').textContent = '';
  dismissedChallenges.clear();
  challengeShownKey = '';
  pendingSmsStatusAccount = '';
  Object.keys(sectionCache).forEach(key => { sectionCache[key] = null; });
  responseViews.clear();
  responseAccount = '';
  $('school-responses').replaceChildren();
  $('responses-updated').textContent = '';
}

function showLogin(message = '', code = '') {
  admin = null;
  clearTimeout(refreshTimer);
  refreshVersion++;
  resetWorkspace();
  const localGate = code === 'local_token_required' || code === 'host_rejected';
  document.title = localGate ? APP_TITLE : `登录 · ${APP_TITLE}`;
  $('dashboard').hidden = true;
  $('user-tools').hidden = true;
  $('login-view').hidden = false;
  $('login-title').textContent = localGate ? '请从启动链接访问控制台' : '登录控制台';
  $('login-subtitle').hidden = localGate;
  $('local-auth-hint').hidden = !localGate;
  if (localGate) $('local-auth-hint').textContent = message || errors.local_token_required;
  $('login-form').hidden = localGate;
  $('login-note').hidden = localGate;
  $('login-error').textContent = localGate ? '' : message;
  $('login-form').elements.password.value = '';
}

async function refresh() {
  clearTimeout(refreshTimer);
  if (!admin) return;
  const version = ++refreshVersion;
  try {
    const data = await api('accounts');
    if (!Array.isArray(data)) throw requestFailed('请求未完成，请稍后重试。', 'request_failed', 0);
    if (version !== refreshVersion || !admin) return;
    records = data;
    if (!creating && !dirty && !records.some(account => account.id === selected)) {
      selected = records[0]?.id ?? null;
      creating = !records.length;
    }
    render();
    const unhealthy = records.some(account => account.supervisor_healthy === false);
    const nextState = unhealthy ? 'unhealthy' : 'ok';
    $('connection-status').textContent = unhealthy
      ? '管理器异常，请检查服务器后重启服务'
      : '状态更新于 ' + CLOCK_FMT.format(Date.now());
    if (nextState !== lastConnectionState) {
      if (nextState === 'unhealthy') $('connection-alert').textContent = '管理器异常，请检查服务器后重启服务';
      else if (lastConnectionState === 'offline' || lastConnectionState === 'unhealthy') $('connection-alert').textContent = '连接已恢复';
      lastConnectionState = nextState;
    }
  } catch (error) {
    if (version !== refreshVersion || !admin) return;
    if (error.status === 401) {
      const code = error.code || 'authentication_required';
      showLogin(errors[code] || errors.authentication_required, code);
      return;
    }
    $('connection-status').textContent = '连接暂时中断，正在重试';
    if (lastConnectionState !== 'offline') {
      $('connection-alert').textContent = '连接暂时中断，正在重试';
      lastConnectionState = 'offline';
    }
  }
  if (admin && version === refreshVersion && !document.hidden) refreshTimer = setTimeout(refresh, 2000);
}

document.addEventListener('visibilitychange', () => {
  if (!admin) return;
  if (document.hidden) clearTimeout(refreshTimer);
  else refresh();
});

async function enter(session) {
  admin = session;
  const isLocal = session.mode === 'local';
  $('admin-name').textContent = session.username;
  $('admin-identity').hidden = isLocal;
  $('logout-button').hidden = isLocal;
  $('user-tools').classList.toggle('local-mode', isLocal);
  $('list-note').textContent = isLocal
    ? '关闭网页后，预约任务仍随终端进程继续运行。'
    : '关闭网页或退出登录后，预约任务继续运行。';
  const firstLoad = metadata === null;
  metadata = await api('meta');
  if (firstLoad) buildChoices();
  if (!dirty) draftFor = '';
  $('login-view').hidden = true;
  $('dashboard').hidden = false;
  $('user-tools').hidden = false;
  await refresh();
  const target = $(location.hash.slice(1));
  if (target?.classList.contains('area-target')) target.scrollIntoView();
  else window.scrollTo({ top: 0 });
}

$('login-form').addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector('button');
  button.disabled = true;
  $('login-error').textContent = '';
  try {
    const session = await api('login', 'POST', {
      username: form.elements.username.value.trim(), password: form.elements.password.value,
    });
    form.elements.password.value = '';
    await enter(session);
  } catch (error) {
    $('login-error').textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

$('logout-button').addEventListener('click', async () => {
  if (dirty && !await confirmChoice('有未保存的修改，放弃并退出登录？')) return;
  try {
    await api('logout', 'POST');
    $('account-form').reset();
    showLogin();
  } catch (error) {
    toast(error.message);
  }
});

/* ---------- 账号操作 ---------- */

$('account-form').addEventListener('input', () => {
  dirty = true;
  $('draft-state').textContent = '有未保存的修改';
});

$('account-form').addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = $('save-button');
  const identifier = creating ? null : selected;
  const options = {
    online: form.elements.online.checked,
    offline: form.elements.offline.checked,
    categories: [...form.querySelectorAll('[name=categories]:checked')].map(el => el.value),
    campuses: [...form.querySelectorAll('[name=campuses]:checked')].map(el => el.value),
  };
  const password = form.elements.password;
  const data = {
    name: form.elements.name.value.trim(),
    username: form.elements.username.value.trim(),
    password: password.hidden ? '' : password.value,
    recipient: form.elements.recipient.value.trim(),
    options,
    revision: draftRevision,
  };
  saving = true;
  renderRuntime();
  renderConfig();
  button.disabled = true;
  try {
    const result = await api('accounts' + (identifier ? '/' + identifier : ''), identifier ? 'PUT' : 'POST', data);
    selected = result.id;
    creating = false;
    dirty = false;
    draftFor = '';
    resetAccountPassword(true);
    toast('账号配置已保存。');
    await refresh();
  } catch (error) {
    $('form-error').textContent = error.message;
    $('reload-config').hidden = error.code !== 'configuration_conflict';
  } finally {
    saving = false;
    renderRuntime();
    renderConfig();
  }
});

$('reload-config').addEventListener('click', async () => {
  if (!dirty || await confirmChoice('放弃当前输入，加载最新保存的配置？')) {
    populateForm(current());
    renderRuntime();
    renderConfig();
  }
});

async function action(name) {
  const account = current();
  if (!account) return;
  const key = `${account.id}:${name}`;
  if (busyActions.has(key)) return;
  busyActions.add(key);
  renderRuntime();
  const messages = {
    start: '账号已启动。', stop: '账号已停止。',
    'test-mail': '测试邮件已被 SMTP 接受，请检查收件箱。',
  };
  try {
    await api(`accounts/${account.id}/${name}`, 'POST');
    toast(messages[name] ?? '操作已完成。');
    await refresh();
  } catch (error) {
    toast(error.message);
  } finally {
    busyActions.delete(key);
    renderRuntime();
  }
}
$('start-button').addEventListener('click', () => action('start'));
$('stop-button').addEventListener('click', () => action('stop'));
$('test-mail-button').addEventListener('click', () => action('test-mail'));

$('delete-button').addEventListener('click', async () => {
  const account = current();
  if (!account) return;
  const key = `${account.id}:delete`;
  if (busyActions.has(key)) return;
  const extra = dirty ? ' 此账号还有未保存的修改。' : '';
  if (!await confirmChoice(`删除“${account.name}”的本地凭据、配置和记录？学校已有预约不会取消。${extra}`)) return;
  busyActions.add(key);
  renderRuntime();
  try {
    await api('accounts/' + account.id, 'DELETE');
    dismissedChallenges.delete(account.id);
    dirty = false;
    draftFor = '';
    toast('账号已删除。');
    await refresh();
  } catch (error) {
    toast(error.message);
  } finally {
    busyActions.delete(key);
    renderRuntime();
  }
});

window.addEventListener('beforeunload', event => {
  if (dirty) {
    event.preventDefault();
    event.returnValue = '';
  }
});

/* ---------- 系统设置（config.json） ---------- */

const sourceLabels = { portable: '便携目录', home: '用户目录' };
const modeLabels = { local: '本机模式', server: '服务器模式' };
let settingsRevision = '';

function clearSettingsInvalid() {
  for (const el of $('settings-form').querySelectorAll('[aria-invalid]')) {
    el.removeAttribute('aria-invalid');
  }
}

function parsePortField(input) {
  const raw = input.value.trim();
  if (!/^[0-9]{1,5}$/.test(raw)) return null;
  const value = Number.parseInt(raw, 10);
  return value >= 1 && value <= 65535 ? value : null;
}

function populateSettings(data) {
  settingsRevision = data.revision || '';
  const portInfo = data.active_port && data.active_port !== data.port
    ? `（当前实际监听 ${data.active_port}）`
    : '';
  $('settings-mode').textContent = `${modeLabels[data.mode] || data.mode} · ${data.host}:${data.port}${portInfo}`;
  $('settings-data-dir').textContent = `${data.data_dir}（${sourceLabels[data.data_source] || data.data_source}）`;
  const form = $('settings-form');
  form.elements.port.value = String(data.port);
  form.elements.vpn_ip.value = data.vpn_ip || '';
  form.elements.smtp_username.value = data.smtp?.username || '';
  resetSmtpPassword(Boolean(data.smtp?.has_password));
  form.elements.smtp_host.value = data.smtp?.host || '';
  form.elements.smtp_port.value = String(data.smtp?.port ?? 465);
  form.elements.mail_from.value = data.smtp?.mail_from || '';
  $('settings-advanced').open = Boolean(
    data.smtp?.host || data.smtp?.mail_from || (data.smtp?.port && data.smtp.port !== 465)
  );
  clearSettingsInvalid();
  $('settings-error').textContent = '';
  $('reload-settings').hidden = true;
}

async function openSettingsModal() {
  try {
    const data = await api('settings');
    populateSettings(data);
    $('settings-dialog').showModal();
  } catch (error) {
    toast(error.message);
  }
}

$('settings-button').addEventListener('click', openSettingsModal);
if (!('commandForElement' in HTMLButtonElement.prototype)) {
  for (const button of document.querySelectorAll('button[command="close"][commandfor]')) {
    button.addEventListener('click', () => {
      const dialog = $(button.getAttribute('commandfor') || '');
      if (dialog?.open) dialog.close('');
    });
  }
}
$('settings-dialog').addEventListener('close', () => {
  $('settings-dialog').returnValue = '';
  $('settings-error').textContent = '';
  clearSettingsInvalid();
  resetSmtpPassword(false);
});
$('settings-form').addEventListener('input', event => {
  if (event.target instanceof HTMLElement && event.target.hasAttribute('aria-invalid')) {
    event.target.removeAttribute('aria-invalid');
    $('settings-error').textContent = '';
  }
});
$('reload-settings').addEventListener('click', async () => {
  try {
    populateSettings(await api('settings'));
  } catch (error) {
    $('settings-error').textContent = error.message;
  }
});

$('settings-form').addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const saveButton = $('save-settings');
  clearSettingsInvalid();
  const port = parsePortField(form.elements.port);
  if (port === null) {
    $('settings-port').setAttribute('aria-invalid', 'true');
    $('settings-error').textContent = errors.invalid_port;
    $('settings-port').focus();
    return;
  }
  const smtpPort = parsePortField(form.elements.smtp_port);
  if (smtpPort === null) {
    $('settings-advanced').open = true;
    $('settings-smtp-port').setAttribute('aria-invalid', 'true');
    $('settings-error').textContent = errors.invalid_port;
    $('settings-smtp-port').focus();
    return;
  }
  const password = form.elements.smtp_password;
  const payload = {
    port,
    vpn_ip: form.elements.vpn_ip.value.trim(),
    smtp: {
      host: form.elements.smtp_host.value.trim(),
      port: smtpPort,
      username: form.elements.smtp_username.value.trim(),
      password: password.hidden ? '' : password.value,
      mail_from: form.elements.mail_from.value.trim(),
    },
    revision: settingsRevision,
  };
  saveButton.disabled = true;
  $('settings-error').textContent = '';
  try {
    const saved = await api('settings', 'PUT', payload);
    populateSettings(saved);
    $('settings-dialog').close('');
    const parts = ['系统设置已保存到 config.json。'];
    if (saved.restart_required) parts.push('端口变更将在重启程序后生效。');
    if (Array.isArray(saved.restarted_accounts) && saved.restarted_accounts.length) {
      parts.push(`已安全重启 ${saved.restarted_accounts.length} 个运行中账号。`);
    }
    toast(parts.join(''));
  } catch (error) {
    $('settings-error').textContent = error.message;
    if (error.code === 'invalid_vpn_ip') {
      $('settings-advanced').open = true;
      $('settings-vpn-ip').setAttribute('aria-invalid', 'true');
      $('settings-vpn-ip').focus();
    }
    $('reload-settings').hidden = error.code !== 'configuration_conflict';
  } finally {
    saveButton.disabled = false;
  }
});

(async () => {
  try {
    await enter(await api('session'));
  } catch (error) {
    if (error.code === 'local_token_required' || error.code === 'host_rejected') {
      showLogin(error.message, error.code);
    } else {
      showLogin(error.code === 'authentication_required' ? '' : error.message, error.code);
    }
  }
})();
