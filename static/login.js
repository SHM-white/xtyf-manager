const loginWrap = document.getElementById('login-wrap');
const devBypass = loginWrap.dataset.devBypass === '1';
let currentPortal = loginWrap.dataset.portal === 'association' ? 'association' : 'internal';

const loginForm = document.getElementById('login-form');
const recoveryPanel = document.getElementById('recovery-panel');
const guildSignupPanel = document.getElementById('guild-signup-panel');
const guildResetPanel = document.getElementById('guild-reset-panel');
const switchGuildBtn = document.getElementById('switch-to-guild-portal');

const PORTAL_META = {
  internal: {
    eyebrow: 'TEAM WORKSPACE',
    heading: '巡天御风管理平台',
    sub: '南京航空航天大学 · 巡天御风机甲战队',
    userLabel: '用户名或绑定邮箱',
    userPlaceholder: '请输入用户名或已验证邮箱',
    submitText: '登录',
  },
  association: {
    eyebrow: 'ADVENTURERS GUILD',
    heading: '巡天御风冒险家协会',
    sub: '巡天御风 · 外部酒馆与悬赏任务大厅',
    userLabel: '账号或绑定邮箱',
    userPlaceholder: '请输入酒馆账号或邮箱',
    submitText: '进入酒馆',
  },
};

function applyPortal(portal, syncUrl = true) {
  currentPortal = portal === 'association' ? 'association' : 'internal';
  document.documentElement.dataset.portal = currentPortal;
  loginWrap.dataset.portal = currentPortal;
  const meta = PORTAL_META[currentPortal];
  document.getElementById('login-eyebrow').textContent = meta.eyebrow;
  document.getElementById('login-heading').textContent = meta.heading;
  document.getElementById('login-sub').textContent = meta.sub;
  document.getElementById('login-username-label').textContent = meta.userLabel;
  loginForm.elements.username.placeholder = meta.userPlaceholder;
  document.getElementById('login-submit-btn').textContent = meta.submitText;

  document.querySelectorAll('[data-portal-choice]').forEach(btn => {
    const active = btn.dataset.portalChoice === currentPortal;
    btn.classList.toggle('is-active', active);
    btn.setAttribute('aria-selected', String(active));
  });
  const openRecoveryBtn = document.getElementById('open-recovery');
  const guildActionsBox = document.getElementById('guild-auth-actions');
  openRecoveryBtn.classList.toggle('hidden', currentPortal === 'association');
  openRecoveryBtn.hidden = currentPortal === 'association';
  guildActionsBox.classList.toggle('hidden', currentPortal !== 'association');
  guildActionsBox.hidden = currentPortal !== 'association';
  switchGuildBtn.classList.add('hidden');
  document.getElementById('login-error').classList.add('hidden');

  if (syncUrl) {
    const url = new URL(location.href);
    if (currentPortal === 'association') url.searchParams.set('portal', 'association');
    else url.searchParams.delete('portal');
    history.replaceState(null, '', url.pathname + url.search + url.hash);
  }
}

document.documentElement.dataset.portal = currentPortal;
document.querySelectorAll('[data-portal-choice]').forEach(btn => {
  btn.addEventListener('click', () => applyPortal(btn.dataset.portalChoice, true));
});
switchGuildBtn.addEventListener('click', () => {
  applyPortal('association', true);
  loginForm.elements.password.focus();
});

function showPanel(panel) {
  [loginForm, recoveryPanel, guildSignupPanel, guildResetPanel].forEach(el => {
    el.classList.toggle('hidden', el !== panel);
  });
}

const passwordInput = document.getElementById('login-password');
const passwordToggle = document.querySelector('.login-password-toggle');
passwordToggle.addEventListener('click', () => {
  const visible = passwordInput.type === 'password';
  passwordInput.type = visible ? 'text' : 'password';
  const label = visible ? '隐藏密码' : '显示密码';
  passwordToggle.setAttribute('aria-label', label);
  passwordToggle.title = label;
  passwordToggle.setAttribute('aria-pressed', String(visible));
  passwordToggle.querySelector('.password-show-icon').toggleAttribute('hidden', visible);
  passwordToggle.querySelector('.password-hide-icon').toggleAttribute('hidden', !visible);
});

loginForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (document.getElementById('login-submit-btn').disabled) return;
  loginForm.querySelectorAll('[aria-invalid]').forEach(input => input.removeAttribute('aria-invalid'));
  switchGuildBtn.classList.add('hidden');
  const form = new FormData(loginForm);
  const button = document.getElementById('login-submit-btn');
  button.disabled = true;
  let res;
  try {
    res = await BusinessUI.fetch('/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        username: form.get('username'),
        password: form.get('password'),
        portal: currentPortal,
        next: new URLSearchParams(location.search).get('next'),
      }),
    });
  } catch (error) {
    const el = document.getElementById('login-error');
    el.textContent = error.message || '网络连接失败，请重试';
    el.classList.remove('hidden');
    button.disabled = false;
    return;
  }
  button.disabled = false;
  const data = await res.json().catch(() => ({ ok: false, error: '服务端响应异常' }));
  if (data.ok) {
    location.href = data.redirect === '/association/' ? '/association/#arrive' : (data.redirect || '/');
  } else {
    const el = document.getElementById('login-error');
    el.textContent = data.error || '登录失败';
    if (data.portal_mismatch === 'association') {
      switchGuildBtn.classList.remove('hidden');
    }
    if (res.status === 400) {
      const inputs = loginForm.querySelectorAll('input');
      inputs.forEach(input => input.setAttribute('aria-invalid', 'true'));
      inputs[0]?.focus();
    }
    el.classList.remove('hidden');
  }
});

// ---- 内部系统找回密码 ----
const recoveryRequestForm = document.getElementById('recovery-request-form');
const recoveryConfirmForm = document.getElementById('recovery-confirm-form');
const recoveryMessage = document.getElementById('recovery-message');
let recoveryUsername = '';

function showRecoveryMessage(message, isError = false) {
  recoveryMessage.textContent = message;
  recoveryMessage.classList.toggle('error', isError);
}

function toggleRecovery(open) {
  if (open) {
    showPanel(recoveryPanel);
    recoveryRequestForm.querySelector('[name=recovery_username]').value = loginForm.querySelector('[name=username]').value;
    recoveryRequestForm.querySelector('[name=recovery_username]').focus();
  } else {
    showPanel(loginForm);
    recoveryRequestForm.classList.remove('hidden');
    recoveryConfirmForm.classList.add('hidden');
    recoveryConfirmForm.reset();
    showRecoveryMessage('');
    loginForm.querySelector('[name=password]').focus();
  }
}

async function postJson(url, body) {
  const response = await BusinessUI.fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  return { status: response.status, data: await response.json().catch(() => ({ ok: false, error: '服务器响应异常' })) };
}

document.getElementById('open-recovery').addEventListener('click', () => toggleRecovery(true));
document.getElementById('back-to-login').addEventListener('click', () => toggleRecovery(false));
document.getElementById('recovery-retry').addEventListener('click', () => {
  recoveryConfirmForm.classList.add('hidden');
  recoveryRequestForm.classList.remove('hidden');
  recoveryRequestForm.querySelector('[name=recovery_username]').value = recoveryUsername;
  showRecoveryMessage('');
});

recoveryRequestForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const button = document.getElementById('recovery-request-submit');
  recoveryUsername = new FormData(recoveryRequestForm).get('recovery_username').trim();
  button.disabled = true;
  try {
    const { data } = await postJson('/api/password-recovery/request', { username: recoveryUsername });
    if (!data.ok) throw new Error(data.error || '请求失败');
    recoveryRequestForm.classList.add('hidden');
    recoveryConfirmForm.classList.remove('hidden');
    const devHint = data.dev_code ? `（开发模式验证码：${data.dev_code}）` : '';
    if (data.dev_code) recoveryConfirmForm.querySelector('[name=code]').value = data.dev_code;
    showRecoveryMessage((data.message || '') + devHint);
    recoveryConfirmForm.querySelector('[name=code]').focus();
  } catch (error) {
    showRecoveryMessage(error.message || '网络连接失败，请重试', true);
  } finally {
    button.disabled = false;
  }
});

recoveryConfirmForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const values = new FormData(recoveryConfirmForm);
  if (values.get('new_password') !== values.get('confirm')) {
    showRecoveryMessage('两次输入的新密码不一致', true);
    return;
  }
  const button = document.getElementById('recovery-confirm-submit');
  button.disabled = true;
  try {
    const { data } = await postJson('/api/password-recovery/confirm', {
      username: recoveryUsername, code: values.get('code'), new_password: values.get('new_password'),
    });
    if (!data.ok) throw new Error(data.error || '验证码无效或已过期');
    loginForm.querySelector('[name=username]').value = recoveryUsername;
    toggleRecovery(false);
    const message = document.getElementById('login-success');
    message.textContent = '密码重置成功，请使用新密码登录';
    message.classList.remove('hidden');
    document.getElementById('login-error').classList.add('hidden');
  } catch (error) {
    showRecoveryMessage(error.message || '网络连接失败，请重试', true);
  } finally {
    button.disabled = false;
  }
});

// ---- 外部酒馆注册 ----
const guildSignupForm = document.getElementById('guild-signup-form');
const guildSignupStatus = document.getElementById('guild-signup-status');
const guildSignupCodeWrap = document.getElementById('guild-signup-code-wrap');
const guildSignupSubmit = document.getElementById('guild-signup-submit');

function setSignupCodeVisible(visible) {
  if (devBypass) {
    guildSignupCodeWrap.classList.remove('hidden');
    guildSignupForm.elements.reg_code.disabled = false;
    guildSignupForm.elements.reg_code.required = false;
    guildSignupSubmit.disabled = false;
    return;
  }
  guildSignupCodeWrap.classList.toggle('hidden', !visible);
  guildSignupForm.elements.reg_code.disabled = !visible;
  guildSignupForm.elements.reg_code.required = visible;
  guildSignupSubmit.disabled = !visible;
}

document.getElementById('open-guild-signup').addEventListener('click', () => {
  guildSignupStatus.textContent = '';
  guildSignupStatus.classList.remove('error');
  showPanel(guildSignupPanel);
  guildSignupForm.elements.reg_username.focus();
});
document.getElementById('guild-signup-back').addEventListener('click', () => showPanel(loginForm));

document.getElementById('guild-send-signup-code').addEventListener('click', async () => {
  const { reg_username, reg_email, reg_code } = guildSignupForm.elements;
  if (!reg_username.reportValidity() || !reg_email.reportValidity()) return;
  guildSignupStatus.textContent = '正在发送验证码…';
  guildSignupStatus.classList.remove('error');
  try {
    const { status, data } = await postJson('/association/api/register/code', {
      username: reg_username.value,
      email: reg_email.value,
    });
    if (status >= 400) throw new Error(data.error || '发送失败');
    setSignupCodeVisible(true);
    if (data.dev_code) {
      reg_code.value = data.dev_code;
      guildSignupStatus.textContent = `开发模式验证码：${data.dev_code}（已自动填入，也可留空直接注册）`;
    } else {
      guildSignupStatus.textContent = '验证码已发送，请查收邮箱。';
    }
    reg_code.focus();
  } catch (err) {
    guildSignupStatus.textContent = err.message;
    guildSignupStatus.classList.add('error');
  }
});

guildSignupForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const { reg_username, reg_nickname, reg_real_name, reg_student_id, reg_email, reg_password, reg_code } = guildSignupForm.elements;
  guildSignupStatus.textContent = '正在提交注册…';
  guildSignupStatus.classList.remove('error');
  try {
    const { status, data } = await postJson('/association/api/register', {
      username: reg_username.value,
      nickname: reg_nickname.value,
      real_name: reg_real_name.value,
      student_id: reg_student_id.value,
      email: reg_email.value,
      password: reg_password.value,
      code: reg_code.value,
    });
    if (status >= 400) throw new Error(data.error || '注册失败');
    guildSignupForm.reset();
    setSignupCodeVisible(false);
    showPanel(loginForm);
    loginForm.elements.username.value = data.name;
    loginForm.elements.password.value = '';
    const msg = document.getElementById('login-success');
    msg.textContent = `酒馆账号「${data.name}」注册成功，请输入密码登录。`;
    msg.classList.remove('hidden');
    document.getElementById('login-error').classList.add('hidden');
    loginForm.elements.password.focus();
  } catch (err) {
    guildSignupStatus.textContent = err.message;
    guildSignupStatus.classList.add('error');
  }
});

// ---- 外部酒馆找回密码 ----
const guildResetForm = document.getElementById('guild-reset-form');
const guildResetStatus = document.getElementById('guild-reset-status');

document.getElementById('open-guild-reset').addEventListener('click', () => {
  guildResetStatus.textContent = '';
  guildResetStatus.classList.remove('error');
  guildResetForm.elements.ext_reset_account.value = loginForm.elements.username.value;
  showPanel(guildResetPanel);
  guildResetForm.elements.ext_reset_account.focus();
});
document.getElementById('guild-reset-back').addEventListener('click', () => showPanel(loginForm));

document.getElementById('guild-send-reset-code').addEventListener('click', async () => {
  const { ext_reset_account, ext_reset_code } = guildResetForm.elements;
  if (!ext_reset_account.reportValidity()) return;
  guildResetStatus.textContent = '正在发送验证码…';
  guildResetStatus.classList.remove('error');
  try {
    const { status, data } = await postJson('/association/api/password-reset/code', {
      account: ext_reset_account.value,
    });
    if (status >= 400) throw new Error(data.error || '发送失败');
    if (data.dev_code) {
      ext_reset_code.value = data.dev_code;
      guildResetStatus.textContent = `开发模式验证码：${data.dev_code}（已自动填入）`;
    } else {
      guildResetStatus.textContent = '如该账号已绑定邮箱，验证码将发送到该邮箱。';
    }
    ext_reset_code.focus();
  } catch (err) {
    guildResetStatus.textContent = err.message;
    guildResetStatus.classList.add('error');
  }
});

guildResetForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const { ext_reset_account, ext_reset_code, ext_reset_password } = guildResetForm.elements;
  guildResetStatus.textContent = '正在重置密码…';
  guildResetStatus.classList.remove('error');
  try {
    const { status, data } = await postJson('/association/api/password-reset', {
      account: ext_reset_account.value,
      code: ext_reset_code.value,
      password: ext_reset_password.value,
    });
    if (status >= 400) throw new Error(data.error || '重置失败');
    guildResetForm.reset();
    showPanel(loginForm);
    loginForm.elements.username.value = data.name || ext_reset_account.value;
    loginForm.elements.password.value = '';
    const msg = document.getElementById('login-success');
    msg.textContent = '密码重置成功，请使用新密码登录。';
    msg.classList.remove('hidden');
    document.getElementById('login-error').classList.add('hidden');
    loginForm.elements.password.focus();
  } catch (err) {
    guildResetStatus.textContent = err.message;
    guildResetStatus.classList.add('error');
  }
});
