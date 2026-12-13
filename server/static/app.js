/* SmartDeskDisplay Unified Web Console */
const state = {
  setup: null,
  presets: { llm: [], asr: [], tts: [] },
  ocrTemplates: [],
  settings: null,
  devices: [],
  pendingActivations: [],
  persona: null,
  personaPresets: [],
  voices: [],
  schedules: [],
  wakeWords: [],
  wiz: {
    llmProvider: 'deepseek',
    city: { name: '北京', latitude: 39.9042, longitude: 116.4074 },
  },
  selectedLlmProvider: 'deepseek',
};

function toast(msg, kind = 'ok') {
  const host = document.getElementById('toastHost');
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  el.textContent = msg;
  host.appendChild(el);
  setTimeout(() => { el.remove(); }, 3400);
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
    ...opts,
  });
  const ct = res.headers.get('content-type') || '';
  if (!ct.includes('application/json')) {
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res;
  }
  const data = await res.json();
  if (!res.ok) {
    const err = new Error(data.msg || data.error || `HTTP ${res.status}`);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

function escapeHtml(str) {
  return String(str || '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

function checkActivationHash() {
  if (document.getElementById('appView').classList.contains('hidden')) return;
  const code = new URLSearchParams(window.location.hash.slice(1)).get('activate');
  if (!/^\d{6}$/.test(code || '') || document.getElementById('activateDeviceBtn').disabled) return;
  switchTab('devices', false);
  openBindDialog(code);
}

window.addEventListener('hashchange', checkActivationHash);

async function bootstrap() {
  try {
    const [setupRes, presetRes] = await Promise.all([
      api('/api/setup/status'),
      api('/api/providers/presets'),
    ]);
    state.setup = setupRes;
    state.presets = presetRes.presets;
    state.ocrTemplates = presetRes.ocr_templates || [];

    document.getElementById('sideVersion').textContent = `v${setupRes.version}`;
    document.getElementById('sideServerUrl').textContent = setupRes.server_url;

    if (!setupRes.initialized) {
      showView('setupView');
      initWizardUi();
      return;
    }
    if (!setupRes.authenticated) {
      showView('loginView');
      return;
    }
    showView('appView');
    checkActivationHash();
    await loadAllConsoleData();
  } catch (err) {
    toast('加载控制台失败：' + err.message, 'err');
  }
}

function showView(id) {
  ['setupView', 'loginView', 'appView'].forEach(v => {
    document.getElementById(v).classList.toggle('hidden', v !== id);
  });
}

/* ==================== Onboarding Wizard ==================== */
function initWizardUi() {
  document.getElementById('wizServerInfo').textContent =
    `本机局域网地址：${state.setup.server_url}（已自动开启局域网 mDNS / UDP 发现）`;

  const llmBox = document.getElementById('wizLlmCards');
  llmBox.innerHTML = '';
  state.presets.llm.forEach(p => {
    const card = document.createElement('button');
    card.type = 'button';
    card.className = 'choice-card' + (p.id === state.wiz.llmProvider ? ' selected' : '');
    card.innerHTML = `<div class="choice-title">${escapeHtml(p.name)}</div><div class="choice-desc">${escapeHtml(p.hint)}</div>`;
    card.onclick = () => selectWizLlm(p.id);
    llmBox.appendChild(card);
  });
  const asrSel = document.getElementById('wizAsrProvider');
  asrSel.innerHTML = state.presets.asr.map(p => `<option value="${p.id}">${escapeHtml(p.name)}</option>`).join('');
  selectWizLlm(state.wiz.llmProvider);
  if (state.setup && state.setup.has_llm_key) {
    document.getElementById('wizLlmKey').placeholder = '已检测到 .env 预设 Key，留空即沿用，或粘贴新 Key 覆盖';
  }

  const voiceSel = document.getElementById('wizTtsVoice');
  const starterVoices = [
    ['zh-CN-XiaoxiaoNeural', '晓晓 · 温暖自然女声（推荐）'],
    ['zh-CN-XiaoyiNeural', '晓伊 · 甜美灵动女声'],
    ['zh-CN-YunxiNeural', '云希 · 清朗阳光男声'],
    ['zh-CN-YunjianNeural', '云健 · 沉稳磁性男声'],
    ['zh-TW-HsiaoChenNeural', '晓臻 · 温柔台湾腔'],
    ['zh-CN-liaoning-XiaobeiNeural', '晓北 · 幽默东北话'],
  ];
  voiceSel.innerHTML = starterVoices.map(([id, label]) => `<option value="${id}">${label}</option>`).join('');
}

function selectWizLlm(pid) {
  state.wiz.llmProvider = pid;
  const preset = state.presets.llm.find(x => x.id === pid);
  if (preset) {
    document.getElementById('wizLlmBase').value = preset.base_url;
    document.getElementById('wizLlmModel').value = preset.default_model;
  }
  const asrSel = document.getElementById('wizAsrProvider');
  if (asrSel && asrSel.options.length > 0) {
    const matchedAsr = state.presets.asr.find(a => a.id === pid);
    asrSel.value = matchedAsr ? matchedAsr.id : 'siliconflow';
    onWizAsrChange();
  }
  document.querySelectorAll('#wizLlmCards .choice-card').forEach((el, idx) => {
    el.classList.toggle('selected', state.presets.llm[idx].id === pid);
  });
}

function onWizAsrChange() {
  const pid = document.getElementById('wizAsrProvider').value;
  const inp = document.getElementById('wizAsrKey');
  inp.placeholder = pid === state.wiz.llmProvider ? '同厂商可留空自动复用 LLM Key' : '请输入该 ASR 服务的 API Key';
}

function wizardNext(step) {
  if (step === 2) {
    const p1 = document.getElementById('wizPass').value;
    const p2 = document.getElementById('wizPass2').value;
    if (p1.length < 6) return toast('控制台密码至少需要 6 位', 'err');
    if (p1 !== p2) return toast('两次输入的密码不一致', 'err');
  }
  [1, 2, 3].forEach(n => {
    document.getElementById(`wizStep${n}`).classList.toggle('hidden', n !== step);
    const pill = document.getElementById(`wizStepPill${n}`);
    pill.className = 'step-pill' + (n === step ? ' active' : (n < step ? ' done' : ''));
  });
}

async function wizardTestLlm() {
  const btn = document.getElementById('wizTestLlmBtn');
  const msg = document.getElementById('wizLlmTestMsg');
  btn.disabled = true;
  msg.textContent = '正在测试连接...';
  try {
    const res = await api('/api/providers/test', {
      method: 'POST',
      body: JSON.stringify({
        kind: 'llm',
        provider: state.wiz.llmProvider,
        base_url: document.getElementById('wizLlmBase').value.trim(),
        model: document.getElementById('wizLlmModel').value.trim(),
        api_key: document.getElementById('wizLlmKey').value.trim(),
      }),
    });
    if (res.ok) {
      msg.style.color = 'var(--ok)';
      msg.textContent = `✅ 连接成功 (${res.latency_ms}ms) · 回复：${res.reply || 'OK'}`;
    } else {
      msg.style.color = 'var(--err)';
      msg.textContent = `❌ ${res.error}`;
    }
  } catch (err) {
    msg.style.color = 'var(--err)';
    msg.textContent = `❌ ${err.message}`;
  } finally {
    btn.disabled = false;
  }
}

async function finishWizard() {
  const btn = document.getElementById('wizFinishBtn');
  btn.disabled = true;
  const asrId = document.getElementById('wizAsrProvider').value;
  const asrPreset = state.presets.asr.find(p => p.id === asrId) || {};
  const llmPreset = state.presets.llm.find(p => p.id === state.wiz.llmProvider) || {};
  const llmKey = document.getElementById('wizLlmKey').value.trim();
  const asrKey = document.getElementById('wizAsrKey').value.trim();

  try {
    await api('/api/setup/complete', {
      method: 'POST',
      body: JSON.stringify({
        password: document.getElementById('wizPass').value,
        llm: {
          provider: state.wiz.llmProvider,
          base_url: document.getElementById('wizLlmBase').value.trim(),
          model: document.getElementById('wizLlmModel').value.trim(),
          api_key: llmKey,
        },
        vlm: {
          use_llm_credentials: true,
          provider: state.wiz.llmProvider,
          base_url: document.getElementById('wizLlmBase').value.trim(),
          model: (llmPreset.vision_models && llmPreset.vision_models[0]) || document.getElementById('wizLlmModel').value.trim(),
        },
        asr: {
          provider: asrId,
          base_url: asrPreset.base_url || '',
          model: asrPreset.default_model || '',
          api_key: asrKey,
          use_llm_key: !asrKey && asrId === state.wiz.llmProvider,
        },
        tts: {
          provider: 'edge_tts',
          voice: document.getElementById('wizTtsVoice').value,
        },
        weather: {
          city_name: state.wiz.city.name,
          latitude: state.wiz.city.latitude,
          longitude: state.wiz.city.longitude,
        },
      }),
    });
    toast('初始化成功！欢迎使用 SmartDeskDisplay', 'ok');
    showView('appView');
    checkActivationHash();
    await loadAllConsoleData();
  } catch (err) {
    toast(err.message, 'err');
  } finally {
    btn.disabled = false;
  }
}

/* ==================== Auth ==================== */
async function doLogin() {
  const pw = document.getElementById('loginPass').value;
  if (!pw) return toast('请输入密码', 'warn');
  try {
    await api('/api/auth/login', { method: 'POST', body: JSON.stringify({ password: pw }) });
    showView('appView');
    checkActivationHash();
    await loadAllConsoleData();
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function doLogout() {
  await api('/api/auth/logout', { method: 'POST' });
  document.getElementById('consoleMenu').setAttribute('aria-expanded', 'false');
  deviceRequest++;
  deviceUpdates.clear();
  deviceDrafts.clear();
  selectedDeviceId = '';
  renderedDeviceId = '';
  deviceListLoaded = false;
  state.devices = [];
  state.pendingActivations = [];
  document.getElementById('deviceControls').replaceChildren();
  renderDevices();
  document.getElementById('deviceCount').textContent = '正在读取设备…';
  document.getElementById('bindDeviceForm').reset();
  clearActivationHash();
  showView('loginView');
}

/* ==================== Navigation ==================== */
function switchTab(tab, refresh = true) {
  ['devices', 'persona', 'schedules', 'models', 'plugins'].forEach(t => {
    document.getElementById(`tab-${t}`).classList.toggle('hidden', t !== tab);
  });
  document.querySelectorAll('.nav-btn').forEach(b => {
    const current = b.dataset.tab === tab;
    b.classList.toggle('active', current);
    if (current) b.setAttribute('aria-current', 'page');
    else b.removeAttribute('aria-current');
  });
  const menu = document.getElementById('consoleMenu');
  if (menu.getAttribute('aria-expanded') === 'true') {
    menu.setAttribute('aria-expanded', 'false');
    menu.focus();
  }
  if (tab === 'devices' && refresh) loadDevices();
  if (tab === 'plugins') loadPlugins();
}

async function loadAllConsoleData() {
  await Promise.all([
    loadSettings(),
    loadDevices(),
    loadPersona(),
    loadSchedules(),
    loadWeatherCurrent(),
    loadFirmwares().catch(() => {}),
    loadPlugins(),
  ]);
}

/* ==================== Devices & 6-Digit Activation ==================== */
const deviceUpdates = new Map();
const deviceDrafts = new Map();
let selectedDeviceId = '';
let renderedDeviceId = '';
let deviceListLoaded = false;
let deviceRequest = 0;
let devicePollTimer;

async function loadDevices({ quiet = false } = {}) {
  const request = ++deviceRequest;
  const refresh = document.getElementById('refreshDevicesBtn');
  const notice = document.getElementById('deviceListNotice');
  if (!quiet) refresh.disabled = true;
  try {
    const res = await api('/api/devices');
    if (request !== deviceRequest) return;
    state.devices = res.devices || [];
    state.pendingActivations = res.pending_activations || [];
    deviceListLoaded = true;
    notice.classList.add('hidden');
    updateDeviceProgress();
    renderDevices();
    if (document.getElementById('bindDeviceDialog').open) renderPendingActivations();
    return true;
  } catch (err) {
    if (request !== deviceRequest || quiet) return;
    notice.textContent = '读取设备列表失败：' + err.message;
    notice.classList.remove('hidden');
    if (!deviceListLoaded) document.getElementById('deviceCount').textContent = '设备列表暂不可用';
  } finally {
    if (request === deviceRequest) refresh.disabled = false;
  }
}

function updateDeviceProgress() {
  const now = Date.now();
  for (const [id, update] of deviceUpdates) {
    const device = state.devices.find(item => item.device_id === id);
    if (device?.online && (!update.version || device.firmware_version === update.version)) {
      deviceUpdates.delete(id);
      toast(update.version ? `${device.name} 已更新至 v${update.version}` : `${device.name} 已上线`);
    } else if (now >= update.deadline) {
      deviceUpdates.delete(id);
      toast(update.version ? `未收到 ${update.name} 的新版本回报，请查看设备状态` : `${update.name} 尚未上线，请检查电源和 Wi-Fi`, 'warn');
    }
  }
}

function pollDeviceUpdates() {
  if (devicePollTimer || !deviceUpdates.size) return;
  devicePollTimer = setTimeout(async () => {
    devicePollTimer = undefined;
    if (!deviceUpdates.size || document.getElementById('appView').classList.contains('hidden')) return;
    await loadDevices({ quiet: true });
    // Expire waits even when the connection to the console fails.
    const pendingCount = deviceUpdates.size;
    updateDeviceProgress();
    if (pendingCount !== deviceUpdates.size) renderDevices();
    pollDeviceUpdates();
  }, 3000);
}

function clearActivationHash() {
  const params = new URLSearchParams(window.location.hash.slice(1));
  if (!params.has('activate')) return;
  params.delete('activate');
  history.replaceState(history.state, '', window.location.pathname + window.location.search + (params.size ? '#' + params : ''));
}

function openBindDialog(code) {
  const dialog = document.getElementById('bindDeviceDialog');
  const input = document.getElementById('actCodeInput');
  if (code !== undefined) input.value = code;
  setActivationError('');
  renderPendingActivations();
  if (!dialog.open) dialog.showModal();
  input.focus();
}

function renderPendingActivations() {
  const box = document.getElementById('pendingActBox');
  const codes = state.pendingActivations.filter(item => /^\d{6}$/.test(item.code));
  box.className = codes.length ? 'pending-activation' : 'hidden';
  box.innerHTML = codes.length ? '<p class="hint">发现待绑定的桌面屏，点击填入激活码</p><div class="btn-row">' +
    codes.map(item => `<button type="button" class="btn sm" data-code="${item.code}">${item.code} · ${escapeHtml(item.device_id)}</button>`).join('') + '</div>' : '';
}

function deviceBadge(device) {
  const update = deviceUpdates.get(device.device_id);
  const waiting = !device.online && update && !update.version;
  const label = device.online ? '在线' : waiting ? '待上线' : '离线';
  return `<span class="badge device-status${device.online ? ' ok' : waiting ? ' warn' : ''}"><span class="dot" aria-hidden="true"></span>${label}</span>`;
}

function renderDevices() {
  const list = document.getElementById('deviceList');
  const focusedDeviceId = list.contains(document.activeElement) ? document.activeElement.dataset.deviceId : null;
  const onlineCount = state.devices.filter(device => device.online).length;
  document.getElementById('deviceCount').textContent = `${state.devices.length} 台设备 · ${onlineCount} 台在线`;
  document.getElementById('deviceEmpty').classList.toggle('hidden', !deviceListLoaded || state.devices.length > 0);
  const selected = state.devices.find(device => device.device_id === selectedDeviceId) ||
    state.devices.find(device => device.online) || state.devices[0];
  selectedDeviceId = selected?.device_id ?? '';
  list.innerHTML = state.devices.map(device => {
    const update = deviceUpdates.get(device.device_id);
    const seen = device.last_seen > 0 ? new Date(device.last_seen * 1000).toLocaleString('zh-CN', {
      month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit',
    }) : '';
    const description = update?.version ? `等待回报 v${update.version}` :
      device.online || !seen ? (device.firmware_version ? `v${device.firmware_version}` : device.board) :
      update ? '绑定成功，等待连接' : `最近在线 ${seen}`;
    return `<li><button type="button" class="device-row" data-device-id="${escapeHtml(device.device_id)}" aria-pressed="${device === selected}">
      <span class="device-thumb${device.online ? '' : ' offline'}" aria-hidden="true"></span>
      <span><strong>${escapeHtml(device.name)}</strong><small>${escapeHtml(description)}</small></span>
      ${deviceBadge(device)}
    </button></li>`;
  }).join('');
  if (focusedDeviceId !== null) {
    [...list.querySelectorAll('button')].find(btn => btn.dataset.deviceId === focusedDeviceId)?.focus({ preventScroll: true });
  }
  renderDeviceControls(selected);
}

const PET_THEMES = [
  {
    id: 'capylulu',
    name: '水豚噜噜',
    sub: '暖阳庭院',
    badge: '水豚互动',
    swatches: ['#F4F1EB', '#E8E3D9', '#C65C26', '#568462'],
    img: '/static/sprites/capylulu_normal.png',
    imgBg: 'linear-gradient(180deg, #F4F1EB 0%, #E8E3D9 100%)',
  },
  {
    id: 'capylulu_dark',
    name: '水豚暗橱窗',
    sub: '琥珀夜灯',
    badge: '水豚互动',
    swatches: ['#151413', '#0B0A0A', '#E08436', '#70AE84'],
    img: '/static/sprites/capylulu_normal.png',
    imgBg: 'linear-gradient(180deg, #1E1A16 0%, #0B0A0A 100%)',
  },
  {
    id: 'matcha_frog',
    name: '抹茶青蛙',
    sub: '荷塘微澜',
    badge: '像素互动',
    swatches: ['#F3F5F0', '#E5E9DF', '#457F54', '#CC6042'],
    svg: '<svg viewBox="0 0 16 16" shape-rendering="crispEdges"><rect x="3" y="2" width="3" height="3" fill="#58A66A"/><rect x="10" y="2" width="3" height="3" fill="#58A66A"/><rect x="4" y="3" width="1" height="1" fill="#1F241D"/><rect x="11" y="3" width="1" height="1" fill="#1F241D"/><rect x="2" y="5" width="12" height="7" fill="#58A66A"/><rect x="3" y="7" width="2" height="1" fill="#F38A7B"/><rect x="11" y="7" width="2" height="1" fill="#F38A7B"/><rect x="6" y="8" width="4" height="1" fill="#1F241D"/><rect x="4" y="9" width="8" height="3" fill="#CFE8B8"/><rect x="2" y="12" width="12" height="2" fill="#4B8B5C"/></svg>',
  },
  {
    id: 'shiba',
    name: '红领巾柴',
    sub: '落日原野',
    badge: '像素互动',
    swatches: ['#F5F2ED', '#E8E3DB', '#C94632', '#4A7BA6'],
    svg: '<svg viewBox="0 0 16 16" shape-rendering="crispEdges"><rect x="2" y="2" width="3" height="3" fill="#E39747"/><rect x="11" y="2" width="3" height="3" fill="#E39747"/><rect x="2" y="5" width="12" height="5" fill="#E39747"/><rect x="4" y="6" width="1" height="1" fill="#2E2219"/><rect x="11" y="6" width="1" height="1" fill="#2E2219"/><rect x="3" y="7" width="10" height="3" fill="#FFF5E4"/><rect x="7" y="8" width="2" height="1" fill="#2E2219"/><rect x="3" y="10" width="10" height="2" fill="#DF4937"/><rect x="3" y="12" width="10" height="2" fill="#E39747"/><rect x="6" y="12" width="4" height="2" fill="#FFF5E4"/></svg>',
  },
  {
    id: 'retro_bot',
    name: '复古掌机',
    sub: '薄荷电玩',
    badge: '像素互动',
    swatches: ['#EFF0EA', '#E2E4DA', '#357A5C', '#D4553A'],
    svg: '<svg viewBox="0 0 16 16" shape-rendering="crispEdges"><rect x="3" y="2" width="10" height="11" fill="#64B392"/><rect x="4" y="3" width="8" height="5" fill="#DCEAD1"/><rect x="6" y="5" width="1" height="1" fill="#1B2A1E"/><rect x="9" y="5" width="1" height="1" fill="#1B2A1E"/><rect x="6" y="7" width="4" height="1" fill="#1B2A1E"/><rect x="4" y="10" width="2" height="2" fill="#F3C34F"/><rect x="10" y="10" width="2" height="1" fill="#E65C41"/><rect x="10" y="11" width="2" height="1" fill="#3D7E63"/><rect x="5" y="13" width="2" height="2" fill="#1B2A1E"/><rect x="9" y="13" width="2" height="2" fill="#1B2A1E"/></svg>',
  },
  {
    id: 'astro_dark',
    name: '星舰宇航',
    sub: '星轨搭档',
    badge: '像素互动',
    swatches: ['#0F1D31', '#070D18', '#5AD4C0', '#E66E32'],
    svg: '<svg viewBox="0 0 16 16" shape-rendering="crispEdges"><rect x="7" y="1" width="2" height="1" fill="#F06A2E"/><rect x="4" y="3" width="8" height="7" fill="#EEF2F7"/><rect x="5" y="4" width="6" height="5" fill="#1E304B"/><rect x="6" y="6" width="1" height="1" fill="#62DFCC"/><rect x="9" y="6" width="1" height="1" fill="#62DFCC"/><rect x="3" y="10" width="10" height="4" fill="#B5C3D4"/><rect x="6" y="11" width="1" height="1" fill="#F06A2E"/><rect x="9" y="11" width="1" height="1" fill="#4CC98D"/><rect x="5" y="14" width="2" height="1" fill="#1E304B"/><rect x="9" y="14" width="2" height="1" fill="#1E304B"/></svg>',
  },
];

function renderDeviceControls(device) {
  const panel = document.getElementById('deviceControls');
  const draft = document.getElementById('deviceSpeechInput');
  if (draft) deviceDrafts.set(renderedDeviceId, draft.value);
  const sameDevice = !!device && renderedDeviceId === device.device_id;
  const online = !!device?.online;
  if (sameDevice && panel.dataset.online === String(online) && panel.contains(document.activeElement) &&
      !document.activeElement.closest('summary')) return;

  const open = sameDevice ? Array.from(panel.querySelectorAll('details'), details => details.open ? ' open' : '') : [];
  panel.classList.toggle('hidden', !device);
  renderedDeviceId = device?.device_id ?? '';
  panel.dataset.online = String(online);
  if (!device) {
    panel.replaceChildren();
    return;
  }
  const telemetry = device.telemetry || {};
  const config = device.config || {};
  const volume = Number(telemetry.volume ?? config.volume ?? 60);
  const brightness = Math.round(Number(telemetry.brightness ?? config.brightness ?? 220) * 100 / 255);
  const activeTheme = String(telemetry.pet_theme ?? config.pet_theme ?? 'capylulu');
  const nightAuto = Boolean(telemetry.night_auto_theme ?? config.night_auto_theme ?? false);
  const themeCardsHtml = PET_THEMES.map(t => {
    const active = activeTheme === t.id;
    const avatar = t.img
      ? `<img class="pet-theme-img" src="${t.img}" style="background:${t.imgBg || t.swatches[1]}" alt="${escapeHtml(t.name)}">`
      : `<span class="pet-theme-svg" style="background:${t.swatches[1]}">${t.svg}</span>`;
    const dots = t.swatches.map(c => `<i style="background:${c}"></i>`).join('');
    return `
      <button type="button" class="pet-theme-card${active ? ' active' : ''}" data-command="set_theme" data-theme="${t.id}" aria-pressed="${active}">
        ${t.badge ? `<span class="pet-theme-tag">${t.badge}</span>` : ''}
        ${avatar}
        <span class="pet-theme-name">${escapeHtml(t.name)}</span>
        <span class="pet-theme-sub">${escapeHtml(t.sub)}</span>
        <span class="pet-theme-dots">${dots}</span>
      </button>`;
  }).join('');
  const pending = deviceUpdates.get(device.device_id);
  const offlineMessage = pending?.version ? '已发送升级指令，正在等待设备回报版本。' :
    pending ? '已绑定，正在等待桌面屏连接。' : '设备离线。请检查桌面屏的电源与 Wi-Fi。';
  panel.innerHTML = `
    <header class="device-control-head">
      <div><p class="card-sub">设备控制</p><h2>${escapeHtml(device.name)}</h2></div>${deviceBadge(device)}
    </header>
    ${online ? `
      <div class="device-slider">
        <label for="deviceVolume">音量 <output for="deviceVolume">${volume}%</output></label>
        <input id="deviceVolume" type="range" min="0" max="100" value="${volume}" data-command="set_volume">
      </div>
      <div class="device-slider">
        <label for="deviceBrightness">背光亮度 <output for="deviceBrightness">${brightness}%</output></label>
        <input id="deviceBrightness" type="range" min="8" max="100" value="${brightness}" data-command="set_brightness">
      </div>
      <fieldset class="device-views">
        <legend>切换屏幕视图</legend>
        <div class="btn-row">
          <button type="button" class="btn sm" data-command="switch_view" data-view="clock">时钟</button>
          <button type="button" class="btn sm" data-command="switch_view" data-view="calendar">日历</button>
          <button type="button" class="btn sm" data-command="switch_view" data-view="pc_monitor">PC 监控</button>
          <button type="button" class="btn sm" data-command="switch_view" data-view="night">深夜躺平</button>
        </div>
      </fieldset>` : `<p class="card-sub">${offlineMessage}</p>`}
    <fieldset class="device-themes">
      <legend>宠物主题与皮肤（零重启热切）</legend>
      <div class="pet-theme-grid">${themeCardsHtml}</div>
      <label class="theme-night-toggle" for="deviceNightAuto">
        <input type="checkbox" id="deviceNightAuto" data-command="set_night_auto"${nightAuto ? ' checked' : ''}>
        <span>23:00 自动切入深夜躺平省电屏</span>
      </label>
    </fieldset>
    <details class="device-control-details"${open[0] || ''}>
      <summary>设备信息</summary>
      <p class="card-sub">${escapeHtml(device.board || '--')} · ${device.firmware_version ? 'v' + escapeHtml(device.firmware_version) : '版本未知'}</p>
      <p class="card-sub">${escapeHtml(device.device_id)} · ${escapeHtml(device.last_ip || '--')}</p>
      ${online ? `<div class="telemetry-strip">
        ${telemetry.wifi_rssi ? `<span class="badge">Wi-Fi ${Number(telemetry.wifi_rssi)} dBm</span>` : ''}
        ${telemetry.heap_free ? `<span class="badge">SRAM ${Math.round(telemetry.heap_free / 1024)} KB</span>` : ''}
        ${telemetry.psram_free ? `<span class="badge">PSRAM ${Math.round(telemetry.psram_free / 1024)} KB</span>` : ''}
        ${telemetry.battery_percent !== undefined ? `<span class="badge">电量 ${Number(telemetry.battery_percent)}%</span>` : ''}
        ${telemetry.ble_connected !== undefined ? `<span class="badge">蓝牙 ${telemetry.ble_connected ? '已连接' : '未连接'}</span>` : ''}
        ${telemetry.running_partition ? `<span class="badge">分区 ${escapeHtml(telemetry.running_partition)}</span>` : ''}
      </div>` : ''}
    </details>
    ${online || !device.legacy ? `
      <details class="device-control-details"${open[1] || ''}>
        <summary>更多操作</summary>
        <div class="btn-row">
          ${online ? `
            <button type="button" class="btn sm" data-command="test_speaker">测试喇叭</button>
            <button type="button" class="btn sm" data-command="reboot">重启</button>
            <button type="button" class="btn sm" data-command="enter_portal">进入配网</button>` : ''}
          ${!device.legacy ? '<button type="button" class="btn danger sm" data-command="unbind">解绑</button>' : ''}
        </div>
        ${online ? `
          <label for="deviceSpeechInput">播报或 AI 对话</label>
          <input type="text" id="deviceSpeechInput" placeholder="输入文字" maxlength="512" value="${escapeHtml(deviceDrafts.get(device.device_id))}">
          <div class="btn-row">
            <button type="button" class="btn sm" data-command="say">播报</button>
            <button type="button" class="btn sm" data-command="chat">AI 对话</button>
          </div>` : ''}
      </details>` : ''}`;
}

function setActivationError(message) {
  const input = document.getElementById('actCodeInput');
  document.getElementById('activationError').textContent = message;
  if (message) input.setAttribute('aria-invalid', 'true');
  else input.removeAttribute('aria-invalid');
}

async function activateDevice() {
  const form = document.getElementById('bindDeviceForm');
  const input = document.getElementById('actCodeInput');
  const code = input.value.trim();
  const name = document.getElementById('actNameInput').value.trim();
  const submit = document.getElementById('activateDeviceBtn');
  if (submit.disabled) return;
  if (!/^\d{6}$/.test(code)) {
    setActivationError('请输入 6 位数字激活码。');
    input.focus();
    return;
  }
  submit.disabled = true;
  document.getElementById('cancelBindBtn').disabled = true;
  setActivationError('');
  try {
    const res = await api('/api/devices/activate', {
      method: 'POST',
      body: JSON.stringify({ code, name }),
    });
    selectedDeviceId = res.device.device_id;
    deviceUpdates.set(selectedDeviceId, { name: res.device.name, deadline: Date.now() + 35000 });
    state.devices = state.devices.filter(device => device.device_id !== selectedDeviceId);
    state.devices.push({ ...res.device, online: false });
    state.pendingActivations = state.pendingActivations.filter(item => item.code !== code);
    deviceListLoaded = true;
    renderDevices();
    form.reset();
    clearActivationHash();
    document.getElementById('bindDeviceDialog').close();
    document.getElementById('bindDeviceBtn').focus({ preventScroll: true });
    toast('绑定成功，等待桌面屏上线');
    pollDeviceUpdates();
    await loadDevices({ quiet: true });
  } catch (err) {
    setActivationError(err.message);
    input.focus();
  } finally {
    submit.disabled = false;
    document.getElementById('cancelBindBtn').disabled = false;
  }
}

function sendDevCmd(deviceId, command, extra = {}) {
  return api(`/api/devices/${encodeURIComponent(deviceId)}/command`, {
    method: 'POST',
    body: JSON.stringify({ command, ...extra }),
  });
}

async function handleDeviceCommand(button) {
  const deviceId = selectedDeviceId;
  const { command, view, theme } = button.dataset;
  if (command === 'unbind') {
    await unbindDevice(deviceId);
    return;
  }
  if (command === 'set_theme' && theme) {
    const dev = state.devices.find(d => d.device_id === deviceId);
    button.disabled = true;
    try {
      await api(`/api/devices/${encodeURIComponent(deviceId)}`, {
        method: 'PATCH',
        body: JSON.stringify({ pet_theme: theme }),
      });
      if (dev) {
        dev.config = { ...(dev.config || {}), pet_theme: theme };
        if (dev.telemetry) dev.telemetry.pet_theme = theme;
      }
      const meta = PET_THEMES.find(t => t.id === theme);
      const panel = document.getElementById('deviceControls');
      panel.querySelectorAll('.pet-theme-card').forEach(card => {
        const isOn = card.dataset.theme === theme;
        card.classList.toggle('active', isOn);
        card.setAttribute('aria-pressed', String(isOn));
      });
      toast(`已切换宠物主题：${meta ? meta.name : theme}`);
    } catch (err) {
      toast(err.message, 'err');
    } finally {
      button.disabled = false;
    }
    return;
  }
  const input = document.getElementById('deviceSpeechInput');
  const speech = command === 'say' || command === 'chat';
  const text = speech ? input.value.trim() : '';
  if (speech && !text) {
    toast('请先输入文字', 'warn');
    input.focus();
    return;
  }
  button.disabled = true;
  try {
    await sendDevCmd(deviceId, command, speech ? { text } : view ? { view } : {});
    if (speech && input.value.trim() === text) {
      input.value = '';
      if (deviceDrafts.get(deviceId)?.trim() === text) deviceDrafts.delete(deviceId);
    }
    toast(command === 'chat' ? '已发起 AI 对话' : command === 'say' ? '已发送播报' : '指令已下发');
  } catch (err) {
    toast(err.message, 'err');
  } finally {
    button.disabled = false;
  }
}

async function unbindDevice(deviceId) {
  if (!confirm('确认解绑该设备？解绑后设备将断开连接并重新显示 6 位激活码。')) return;
  try {
    await api(`/api/devices/${encodeURIComponent(deviceId)}`, { method: 'DELETE' });
    deviceUpdates.delete(deviceId);
    deviceDrafts.delete(deviceId);
    toast('设备已解绑');
    await loadDevices();
  } catch (err) {
    toast(err.message, 'err');
  }
}

/* ==================== Weather ==================== */
async function loadWeatherCurrent() {
  try {
    const res = await api('/api/weather/current');
    renderWeatherSummary(res.weather);
  } catch (_) {
    renderWeatherSummary(null);
  }
}

async function refreshWeatherNow() {
  try {
    const res = await api('/api/weather/refresh', { method: 'POST' });
    renderWeatherSummary(res.weather);
    toast('天气已刷新并推送至在线桌面屏', 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
}

function renderWeatherSummary(w) {
  const el = document.getElementById('weatherSummary');
  if (!w) {
    el.textContent = '暂未获取到天气数据';
    return;
  }
  el.textContent = `${w.city} · ${w.text} · ${w.temp}°C · 湿度 ${w.humidity}%`;
}

async function searchCityFor(scope) {
  const q = document.getElementById(scope === 'wiz' ? 'wizCityQuery' : 'mainCityQuery').value.trim();
  const box = document.getElementById(scope === 'wiz' ? 'wizCityResults' : 'mainCityResults');
  box.innerHTML = '<span class="hint">搜索中...</span>';
  try {
    const res = await api(`/api/weather/search?q=${encodeURIComponent(q)}`);
    const cities = res.cities || [];
    if (!cities.length) {
      box.innerHTML = '<span class="hint">未找到匹配城市</span>';
      return;
    }
    box.innerHTML = '';
    cities.forEach(c => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'btn sm';
      btn.textContent = `${c.name}${c.admin ? ' · ' + c.admin : ''}`;
      btn.onclick = async () => {
        if (scope === 'wiz') {
          state.wiz.city = c;
          document.getElementById('wizCitySelected').textContent = `当前选择：${c.name} (${c.latitude}, ${c.longitude})`;
          box.innerHTML = '';
        } else {
          try {
            await api('/api/settings', {
              method: 'POST',
              body: JSON.stringify({
                weather: { city_name: c.name, latitude: c.latitude, longitude: c.longitude },
              }),
            });
            box.innerHTML = '';
            toast(`天气城市已切换为 ${c.name}，正在同步给桌面屏`);
            setTimeout(loadWeatherCurrent, 1200);
          } catch (err) {
            toast(err.message, 'err');
          }
        }
      };
      box.appendChild(btn);
    });
  } catch (err) {
    box.innerHTML = `<span class="hint">${escapeHtml(err.message)}</span>`;
  }
}

/* ==================== Firmware OTA ==================== */
let firmwareReleases = [];

async function loadFirmwares() {
  const box = document.getElementById('firmwareList');
  try {
    const res = await api('/api/firmware');
    const rels = firmwareReleases = res.releases || [];
    if (!rels.length) {
      box.innerHTML = '<div class="hint">暂无已上传固件包。</div>';
      return;
    }
    box.innerHTML = rels.slice(0, 5).map(r => `
      <div class="schedule-item">
        <div class="sched-left">
          <span class="badge ${r.is_active ? 'ok' : ''}">v${escapeHtml(r.version)}</span>
          <span class="sched-text">${escapeHtml(r.board)} · ${(r.size_bytes / 1024).toFixed(0)} KB ${r.notes ? '· ' + escapeHtml(r.notes) : ''}</span>
        </div>
        <span class="hint">${escapeHtml(r.sha256.slice(0, 10))}</span>
      </div>
    `).join('');
  } catch (err) {
    box.textContent = '无法读取固件包：' + err.message;
    throw err;
  }
}

async function uploadFirmware() {
  const fileEl = document.getElementById('fwFile');
  const version = document.getElementById('fwVersion').value.trim();
  const board = document.getElementById('fwBoard').value.trim() || 'esp32-s3-devkitc-1';
  const notes = document.getElementById('fwNotes').value.trim();
  if (!version) return toast('请填写固件版本号，例如 0.7.7', 'warn');
  if (!fileEl.files || !fileEl.files[0]) return toast('请选择 .bin 固件文件', 'warn');
  const submit = document.getElementById('uploadFirmwareBtn');
  if (submit.disabled) return;
  submit.disabled = true;
  const fd = new FormData();
  fd.append('version', version);
  fd.append('board', board);
  fd.append('notes', notes);
  fd.append('file', fileEl.files[0]);
  try {
    const res = await fetch('/api/firmware/upload', { method: 'POST', credentials: 'same-origin', body: fd });
    const data = await res.json();
    if (!res.ok) throw new Error(data.msg || '上传失败');
    toast(data.msg, 'ok');
    fileEl.value = '';
    await loadFirmwares().catch(() => {});
  } catch (err) {
    toast(err.message, 'err');
  } finally {
    submit.disabled = false;
  }
}

function selectedFirmware() {
  const id = document.getElementById('firmwareRelease').value;
  return firmwareReleases.find(release => String(release.id) === id);
}

function firmwareCandidates(release) {
  return release ? state.devices.filter(device => device.online && device.board === release.board &&
    device.firmware_version !== release.version && !deviceUpdates.get(device.device_id)?.version) : [];
}

let offeredFirmwareTargets = [];

function renderFirmwareTargets() {
  const release = selectedFirmware();
  const targets = document.getElementById('firmwareTarget');
  const hint = document.getElementById('firmwareTargetHint');
  offeredFirmwareTargets = firmwareCandidates(release);
  targets.replaceChildren(...offeredFirmwareTargets.map(device =>
    new Option(`${device.name} · ${device.firmware_version ? 'v' + device.firmware_version : '版本未知'}`, device.device_id)
  ));
  if (offeredFirmwareTargets.length > 1) {
    targets.add(new Option(`全部匹配设备（${offeredFirmwareTargets.length} 台）`, 'all'));
  }
  if (!offeredFirmwareTargets.length) targets.add(new Option('无可用设备', ''));
  targets.disabled = !offeredFirmwareTargets.length;
  document.getElementById('confirmFirmwarePushBtn').disabled = targets.disabled;
  hint.textContent = !release ? '请先上传固件包。' : targets.disabled ?
    '需要同板型、在线、版本不同且没有正在等待回报的设备。' : '仅显示符合升级条件的设备。';
}

async function openFirmwarePushDialog() {
  const trigger = document.getElementById('openFirmwarePushBtn');
  trigger.disabled = true;
  try {
    const [, devicesLoaded] = await Promise.all([loadFirmwares(), loadDevices()]);
    if (!devicesLoaded) return;
    const versions = document.getElementById('firmwareRelease');
    const releases = firmwareReleases.filter(release => release.is_active);
    versions.replaceChildren(...releases.map(release => new Option(`v${release.version} · ${release.board}`, release.id)));
    if (!releases.length) versions.add(new Option('暂无固件包', ''));
    versions.disabled = !releases.length;
    document.getElementById('firmwarePushError').textContent = '';
    renderFirmwareTargets();
    document.getElementById('firmwarePushDialog').showModal();
    if (!versions.disabled) versions.focus();
  } catch (err) {
    toast(err.message, 'err');
  } finally {
    trigger.disabled = false;
  }
}

async function pushLatestFirmware() {
  const release = selectedFirmware();
  const target = document.getElementById('firmwareTarget').value;
  const choices = offeredFirmwareTargets.filter(device => target === 'all' || device.device_id === target);
  const submit = document.getElementById('confirmFirmwarePushBtn');
  const cancel = document.getElementById('cancelFirmwarePushBtn');
  const error = document.getElementById('firmwarePushError');
  if (!release || !choices.length || submit.disabled) return;
  submit.disabled = cancel.disabled = true;
  error.textContent = '';
  try {
    const res = await api('/api/firmware/push', {
      method: 'POST',
      body: JSON.stringify({
        board: release.board,
        expected_release_id: release.id,
        device_ids: choices.map(device => device.device_id),
      }),
    });
    const pushedIds = new Set(res.pushed_device_ids);
    const failedCount = res.failed_device_ids.length;
    for (const device of choices.filter(item => pushedIds.has(item.device_id))) {
      deviceUpdates.set(device.device_id, { name: device.name, version: res.version, deadline: Date.now() + 120000 });
    }
    document.getElementById('firmwarePushDialog').close();
    document.getElementById('openFirmwarePushBtn').focus();
    const message = `已向 ${res.pushed_to} 台设备发送 v${res.version} 升级指令`;
    toast(failedCount ? `${message}，${failedCount} 台连接断开` : message, failedCount ? 'warn' : 'ok');
    renderDevices();
    pollDeviceUpdates();
  } catch (err) {
    error.textContent = err.message;
  } finally {
    submit.disabled = cancel.disabled = false;
  }
}

/* ==================== Persona & Dual-Mode Voice Studio ==================== */
async function loadPersona() {
  try {
    const res = await api('/api/persona');
    state.persona = res.config;
    state.personaPresets = res.presets || [];
    state.voices = res.voices || [];
    renderPersonaUi();
  } catch (err) {
    toast('加载角色配置失败：' + err.message, 'err');
  }
}

function renderPersonaUi() {
  if (!state.persona) return;
  document.getElementById('personaCurrentBadge').textContent =
    `${state.persona.persona_name} · ${state.persona.voice_name}`;

  const grid = document.getElementById('personaGrid');
  grid.innerHTML = '';
  state.personaPresets.forEach(p => {
    const card = document.createElement('div');
    card.className = 'choice-card' + (p.id === state.persona.persona_id ? ' selected' : '');
    card.innerHTML = `
      <div class="choice-title">
        <span>${escapeHtml(p.name)}</span>
        <span class="badge">${escapeHtml(p.badge || '预设')}</span>
      </div>
      <div class="choice-desc">${escapeHtml(p.summary || '')}</div>
      ${p.is_custom ? `<div style="margin-top:6px;"><button class="btn danger sm" onclick="event.stopPropagation();deleteCustomPersona('${p.id}')">删除</button></div>` : ''}
    `;
    card.onclick = () => {
      state.persona.persona_id = p.id;
      if (p.recommended_voice) {
        state.persona.voice = p.recommended_voice;
        state.persona.rate_pct = p.recommended_rate || 0;
        state.persona.pitch_hz = p.recommended_pitch || 0;
      }
      renderPersonaUi();
    };
    grid.appendChild(card);
  });

  const activePreset = state.personaPresets.find(p => p.id === state.persona.persona_id);
  document.getElementById('personaExampleBox').textContent = activePreset
    ? `风格预览：你说「${activePreset.example_user || '我今天好累'}」 → 助手：「${activePreset.example_reply || activePreset.preview || ''}」`
    : '';

  // Grouped voice select
  const groups = {};
  state.voices.forEach(v => {
    const g = v.group || '其他';
    if (!groups[g]) groups[g] = [];
    groups[g].push(v);
  });
  const sel = document.getElementById('voiceSelect');
  sel.innerHTML = Object.entries(groups).map(([g, list]) =>
    `<optgroup label="${escapeHtml(g)}">` +
    list.map(v => `<option value="${escapeHtml(v.id)}">${escapeHtml(v.name)} · ${escapeHtml(v.tag)} (${escapeHtml(v.gender)})</option>`).join('') +
    `</optgroup>`
  ).join('');
  sel.value = state.persona.voice;

  document.getElementById('rateSlider').value = state.persona.rate_pct ?? 0;
  document.getElementById('pitchSlider').value = state.persona.pitch_hz ?? 0;
  document.getElementById('userTitleInput').value = state.persona.user_title || '';
  document.getElementById('customPromptInput').value = state.persona.custom_prompt || '';
  updateTuningLabels();
  onVoiceSelectChange();
}

function onVoiceSelectChange() {
  const v = document.getElementById('voiceSelect').value;
  const fixed = v.startsWith('deepseek:') || v.startsWith('openai:');
  document.getElementById('tuningSliders').style.opacity = fixed ? '0.45' : '1';
}

function updateTuningLabels() {
  const r = Number(document.getElementById('rateSlider').value);
  const p = Number(document.getElementById('pitchSlider').value);
  document.getElementById('rateLabel').textContent = `${r >= 0 ? '+' : ''}${r}%`;
  document.getElementById('pitchLabel').textContent = `${p >= 0 ? '+' : ''}${p}Hz`;
}

async function browserPreviewVoice(voice, extra = {}) {
  toast('正在合成试听音频...', 'ok');
  try {
    const res = await fetch('/api/tts/preview_audio', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ voice, ...extra }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.msg || `HTTP ${res.status}`);
    }
    const blob = await res.blob();
    const audio = document.getElementById('previewAudio');
    audio.src = URL.createObjectURL(blob);
    await audio.play();
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function previewPersonaInBrowser() {
  await browserPreviewVoice(document.getElementById('voiceSelect').value, {
    persona_id: state.persona.persona_id,
    rate_pct: Number(document.getElementById('rateSlider').value),
    pitch_hz: Number(document.getElementById('pitchSlider').value),
    text: document.getElementById('previewTextInput').value.trim(),
  });
}

async function previewPersonaOnDevice() {
  try {
    const res = await api('/api/persona/preview', {
      method: 'POST',
      body: JSON.stringify({
        persona_id: state.persona.persona_id,
        voice: document.getElementById('voiceSelect').value,
        rate_pct: Number(document.getElementById('rateSlider').value),
        pitch_hz: Number(document.getElementById('pitchSlider').value),
        text: document.getElementById('previewTextInput').value.trim(),
      }),
    });
    toast(`已在桌面屏播报试听：「${res.text}」`, 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function savePersona() {
  try {
    const res = await api('/api/persona', {
      method: 'POST',
      body: JSON.stringify({
        persona_id: state.persona.persona_id,
        voice: document.getElementById('voiceSelect').value,
        rate_pct: Number(document.getElementById('rateSlider').value),
        pitch_hz: Number(document.getElementById('pitchSlider').value),
        user_title: document.getElementById('userTitleInput').value.trim(),
        custom_prompt: document.getElementById('customPromptInput').value.trim(),
      }),
    });
    state.persona = res.config;
    renderPersonaUi();
    toast(`已保存并热生效：${res.config.persona_name} · ${res.config.voice_name}`, 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
}

function toggleCustomPersonaModal(show) {
  document.getElementById('customPersonaPanel').classList.toggle('hidden', !show);
}

async function saveCustomPersona() {
  try {
    await api('/api/persona/custom', {
      method: 'POST',
      body: JSON.stringify({
        name: document.getElementById('cpName').value.trim(),
        badge: document.getElementById('cpBadge').value.trim(),
        summary: document.getElementById('cpSummary').value.trim(),
        prompt: document.getElementById('cpPrompt').value.trim(),
        preview: document.getElementById('cpPreview').value.trim(),
        recommended_voice: document.getElementById('voiceSelect').value,
      }),
    });
    toggleCustomPersonaModal(false);
    toast('自定义角色已创建', 'ok');
    loadPersona();
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function deleteCustomPersona(pid) {
  if (!confirm('确认删除这个自定义角色？')) return;
  try {
    await api(`/api/persona/custom/${encodeURIComponent(pid)}`, { method: 'DELETE' });
    toast('角色已删除', 'ok');
    loadPersona();
  } catch (err) {
    toast(err.message, 'err');
  }
}

function exportPersonasJson() {
  const customOnly = state.personaPresets.filter(p => p.is_custom);
  const blob = new Blob([JSON.stringify(customOnly, null, 2)], { type: 'application/json' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'smartdesk-personas.json';
  a.click();
}

async function importPersonaJson(input) {
  const file = input.files && input.files[0];
  if (!file) return;
  try {
    const parsed = JSON.parse(await file.text());
    const list = Array.isArray(parsed) ? parsed : [parsed];
    for (const p of list) {
      await api('/api/persona/custom', { method: 'POST', body: JSON.stringify(p) });
    }
    toast(`成功导入 ${list.length} 个角色`, 'ok');
    loadPersona();
  } catch (err) {
    toast('导入失败：' + err.message, 'err');
  }
  input.value = '';
}

/* ==================== Wake Words ==================== */
function renderWakeWords() {
  const box = document.getElementById('wakeChipList');
  box.innerHTML = state.wakeWords.map((w, i) =>
    `<span class="chip">${escapeHtml(w)}<button type="button" onclick="removeWakeWord(${i})">&times;</button></span>`
  ).join('');
}

function addWakeWord() {
  const inp = document.getElementById('wakeNewInput');
  const val = inp.value.trim();
  if (!val) return;
  if (!state.wakeWords.includes(val)) state.wakeWords.push(val);
  inp.value = '';
  renderWakeWords();
}

function removeWakeWord(idx) {
  state.wakeWords.splice(idx, 1);
  renderWakeWords();
}

async function saveWakeWords() {
  if (!state.wakeWords.length) return toast('至少保留一个唤醒词', 'warn');
  try {
    await api('/api/settings', {
      method: 'POST',
      body: JSON.stringify({ assistant: { wake_words: state.wakeWords } }),
    });
    toast('唤醒词已更新并同步至在线设备', 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
}

/* ==================== Schedules & LLM Roster Parser ==================== */
let scheduleParseMode = 'image';
let scheduleImageDataUrl = '';
let scheduleParsedDraft = [];

function setScheduleParseMode(mode) {
  scheduleParseMode = mode === 'text' ? 'text' : 'image';
  document.getElementById('parseImageBox').classList.toggle('hidden', scheduleParseMode !== 'image');
  document.getElementById('parseTextBox').classList.toggle('hidden', scheduleParseMode !== 'text');
  document.getElementById('parseModeImgBtn').className = scheduleParseMode === 'image' ? 'btn primary sm' : 'btn sm';
  document.getElementById('parseModeTextBtn').className = scheduleParseMode === 'text' ? 'btn primary sm' : 'btn sm';
}

function updateScheduleParserHint() {
  const el = document.getElementById('scheduleParserModelHint');
  if (!el || !state.settings) return;
  const llmModel = (state.settings.llm && state.settings.llm.model) || '未配置';
  const vlmModel = (state.settings.vlm && state.settings.vlm.model) || llmModel;
  el.textContent = `当前引擎：视觉读表 ${vlmModel} · 主力大模型 ${llmModel}（支持预览校对后再同步）`;
}

function compressImageToDataUrl(file, maxEdge = 3072, quality = 0.92) {
  return new Promise((resolve, reject) => {
    const fr = new FileReader();
    fr.onerror = () => reject(new Error('读取图片失败'));
    fr.onload = () => {
      const origUrl = fr.result;
      // 保留小于 3.5MB 的原图（避免把高清 Excel PNG 截图转 JPEG 导致小字模糊）
      if (origUrl.length < 4.6 * 1024 * 1024) {
        resolve(origUrl);
        return;
      }
      const img = new Image();
      img.onerror = () => resolve(origUrl);
      img.onload = () => {
        const w = img.naturalWidth || img.width;
        const h = img.naturalHeight || img.height;
        const scale = Math.min(1, maxEdge / Math.max(w, h));
        const cw = Math.max(1, Math.round(w * scale));
        const ch = Math.max(1, Math.round(h * scale));
        const canvas = document.createElement('canvas');
        canvas.width = cw;
        canvas.height = ch;
        const ctx = canvas.getContext('2d');
        ctx.fillStyle = '#ffffff';
        ctx.fillRect(0, 0, cw, ch);
        ctx.drawImage(img, 0, 0, cw, ch);
        resolve(canvas.toDataURL('image/jpeg', quality));
      };
      img.src = origUrl;
    };
    fr.readAsDataURL(file);
  });
}

async function setSchedulePreviewFile(file) {
  if (!file) return;
  try {
    scheduleImageDataUrl = await compressImageToDataUrl(file);
    const box = document.getElementById('ocrImagePreview');
    box.classList.remove('hidden');
    box.innerHTML = `<img src="${scheduleImageDataUrl}" alt="排班表预览" style="max-width:100%;max-height:180px;border-radius:8px;border:1px solid var(--border);display:block;">`;
  } catch (err) {
    toast(err.message || '图片处理失败', 'err');
  }
}

function onScheduleFileSelected(input) {
  if (input.files && input.files[0]) {
    setSchedulePreviewFile(input.files[0]);
  }
}

// 支持在日程页面直接 Ctrl+V / Cmd+V 粘贴排班表截图
document.addEventListener('paste', (ev) => {
  const sec = document.getElementById('tab-schedules');
  if (!sec || sec.classList.contains('hidden')) return;
  const items = ev.clipboardData && ev.clipboardData.items;
  if (!items) return;
  for (const it of items) {
    if (it.type && it.type.startsWith('image/')) {
      const f = it.getAsFile();
      if (f) {
        showScheduleImport(true);
        setScheduleParseMode('image');
        setSchedulePreviewFile(f);
        toast('已粘贴排班表截图，可点击「大模型开始解析」', 'ok');
        break;
      }
    }
  }
});

async function loadSchedules() {
  try {
    const res = await api('/api/schedules');
    state.schedules = res.items || [];
    renderSchedules();
    const tplSel = document.getElementById('ocrTemplate');
    const prevVal = tplSel.value;
    tplSel.innerHTML = state.ocrTemplates.map(t => `<option value="${t.id}">${escapeHtml(t.name)}</option>`).join('');
    if (prevVal && state.ocrTemplates.some(t => t.id === prevVal)) tplSel.value = prevVal;
    if (!state.settings) {
      api('/api/settings').then(r => { state.settings = r.settings; updateScheduleParserHint(); }).catch(() => {});
    } else {
      updateScheduleParserHint();
    }
  } catch (_) {}
}

function renderSchedules() {
  document.getElementById('scheduleCountBadge').textContent = `${state.schedules.length} 条`;
  const box = document.getElementById('scheduleList');
  if (!state.schedules.length) {
    box.innerHTML = '<div class="hint">暂无日程或排班，可在上方添加，或直接对桌面屏说“帮我记一下明天白班”。</div>';
    return;
  }
  box.innerHTML = state.schedules.map(item => `
    <div class="schedule-item ${item.done ? 'done' : ''}">
      <div class="sched-left">
        <input type="checkbox" ${item.done ? 'checked' : ''} onchange="toggleSchedule(${item.id})">
        <span class="sched-text">${escapeHtml(item.text)}</span>
      </div>
      <button class="btn danger sm" onclick="deleteSchedule(${item.id})">删除</button>
    </div>
  `).join('');
}

async function addSchedule() {
  const inp = document.getElementById('newScheduleInput');
  const text = inp.value.trim();
  if (!text) return;
  try {
    const res = await api('/api/schedules', { method: 'POST', body: JSON.stringify({ text }) });
    state.schedules = res.items || [];
    inp.value = '';
    renderSchedules();
    toast('已添加并同步至桌面屏', 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function toggleSchedule(id) {
  await api(`/api/schedules/${id}/toggle`, { method: 'POST' });
  loadSchedules();
}

async function deleteSchedule(id) {
  await api(`/api/schedules/${id}`, { method: 'DELETE' });
  loadSchedules();
}

async function clearAllSchedules() {
  if (!confirm('确认清空全部日程与排班？')) return;
  await api('/api/schedules', { method: 'DELETE' });
  toast('已清空全部日程', 'ok');
  loadSchedules();
}

function renderParsedSchedulePreview(res) {
  const box = document.getElementById('ocrResultBox');
  scheduleParsedDraft = (res.items || []).map(it => ({ text: it.text || '', checked: true }));
  const titleLine = [res.table_title, res.summary].filter(Boolean).join(' · ') || `共解析到 ${scheduleParsedDraft.length} 条记录`;
  const modelBadge = res.model_used ? `<span class="badge ok">${escapeHtml(res.model_used)}</span>` : '';

  if (!scheduleParsedDraft.length) {
    box.innerHTML = `
      <div class="info-banner" style="margin-top:6px;">
        <div><strong>未解析到匹配的排班记录</strong> ${modelBadge}<br><span class="hint">${escapeHtml(res.summary || '请检查筛选姓名是否正确，或尝试勾选两阶段高精度模式 / 填写补充要求。')}</span></div>
      </div>`;
    return;
  }

  const rowsHtml = scheduleParsedDraft.map((item, idx) => `
    <div style="display:flex;align-items:center;gap:8px;margin-bottom:6px;">
      <input type="checkbox" checked style="width:auto;" onchange="scheduleParsedDraft[${idx}].checked=this.checked">
      <input type="text" value="${escapeHtml(item.text)}" style="flex:1;padding:6px 10px;font-size:13px;" oninput="scheduleParsedDraft[${idx}].text=this.value">
    </div>
  `).join('');

  box.innerHTML = `
    <div style="border:1px solid var(--border);border-radius:10px;padding:12px;background:rgba(15,23,42,0.35);">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px;">
        <div style="font-size:13px;font-weight:600;">${escapeHtml(titleLine)}</div>
        ${modelBadge}
      </div>
      <div style="max-height:260px;overflow-y:auto;padding-right:4px;margin-bottom:10px;">${rowsHtml}</div>
      <div class="btn-row">
        <button type="button" class="btn primary sm" onclick="confirmImportParsedSchedules(false)">✅ 追加导入并同步桌面屏</button>
        <button type="button" class="btn sm" onclick="confirmImportParsedSchedules(true)">🔁 替换现有日程</button>
        <button type="button" class="btn ghost sm" onclick="clearParsedPreview()">取消</button>
      </div>
    </div>
  `;
}

function clearParsedPreview() {
  scheduleParsedDraft = [];
  document.getElementById('ocrResultBox').innerHTML = '';
}

async function confirmImportParsedSchedules(replace) {
  const selected = scheduleParsedDraft
    .filter(x => x.checked && (x.text || '').trim())
    .map(x => ({ text: x.text.trim() }));
  if (!selected.length) return toast('请至少勾选一条排班记录', 'warn');
  if (replace && !confirm(`确认用这 ${selected.length} 条记录替换当前全部日程？`)) return;
  try {
    await api('/api/schedules/batch', {
      method: 'POST',
      body: JSON.stringify({ items: selected, replace }),
    });
    toast(`已${replace ? '替换并' : ''}导入 ${selected.length} 条日程，已同步桌面屏`, 'ok');
    clearParsedPreview();
    loadSchedules();
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function runScheduleOcr() {
  const btn = document.getElementById('ocrRunBtn');
  const payload = {
    name: document.getElementById('ocrNameFilter').value.trim(),
    template: document.getElementById('ocrTemplate').value,
    extra_instruction: document.getElementById('ocrExtraInstruction').value.trim(),
  };

  if (scheduleParseMode === 'image') {
    const fileEl = document.getElementById('ocrFileInput');
    if (!scheduleImageDataUrl) {
      if (!fileEl.files || !fileEl.files[0]) return toast('请先选择或粘贴排班表/课表图片', 'warn');
      scheduleImageDataUrl = await compressImageToDataUrl(fileEl.files[0]);
    }
    payload.image = scheduleImageDataUrl;
    payload.deep_refine = document.getElementById('ocrDeepRefine').checked;
  } else {
    const sheetEl = document.getElementById('ocrSheetFileInput');
    const rawText = document.getElementById('ocrRawTextInput').value.trim();
    if (sheetEl && sheetEl.files && sheetEl.files[0]) {
      const file = sheetEl.files[0];
      const b64 = await new Promise((resolve, reject) => {
        const fr = new FileReader();
        fr.onerror = () => reject(new Error('读取表格文件失败'));
        fr.onload = () => {
          const res = String(fr.result || '');
          const idx = res.indexOf(',');
          resolve(idx >= 0 ? res.slice(idx + 1) : res);
        };
        fr.readAsDataURL(file);
      });
      payload.file_b64 = b64;
      payload.file_name = file.name;
    } else if (rawText) {
      payload.raw_text = rawText;
    } else {
      return toast('请上传 .xlsx/.csv 文件，或粘贴排班文字/表格内容', 'warn');
    }
  }

  btn.disabled = true;
  btn.textContent = scheduleParseMode === 'image' && payload.deep_refine
    ? '🧠 大模型读表并逐格核对中...'
    : '⏳ 大模型解析排班中...';
  document.getElementById('ocrResultBox').innerHTML = '<div class="hint">正在调用大模型深度解析排班结构，请稍候...</div>';
  try {
    const res = await api('/api/schedules/parse', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
    renderParsedSchedulePreview(res);
    const cnt = (res.items || []).length;
    if (cnt > 0) {
      toast(`解析完成（${cnt} 条），请确认下方预览后点击导入`, 'ok');
    } else {
      toast('大模型未找到匹配的排班记录', 'warn');
    }
  } catch (err) {
    document.getElementById('ocrResultBox').innerHTML = `<div class="hint" style="color:var(--danger);">${escapeHtml(err.message)}</div>`;
    toast(err.message, 'err');
  } finally {
    btn.disabled = false;
    btn.textContent = '✨ 大模型开始解析';
  }
}

/* ==================== Models & Engines (Hot Reload) ==================== */
async function loadSettings() {
  const res = await api('/api/settings');
  state.settings = res.settings;
  const s = state.settings;

  state.wakeWords = [...(s.assistant.wake_words || ['噜噜', '小智'])];
  renderWakeWords();

  // LLM presets
  state.selectedLlmProvider = s.llm.provider || 'deepseek';
  const box = document.getElementById('llmPresetCards');
  box.innerHTML = '';
  state.presets.llm.forEach(p => {
    const el = document.createElement('button');
    el.type = 'button';
    el.className = 'choice-card' + (p.id === state.selectedLlmProvider ? ' selected' : '');
    el.innerHTML = `<div class="choice-title">${escapeHtml(p.name)}</div><div class="choice-desc">${escapeHtml(p.hint)}</div>`;
    el.onclick = () => pickLlmPreset(p.id);
    box.appendChild(el);
  });

  document.getElementById('llmBaseUrl').value = s.llm.base_url || '';
  document.getElementById('llmModel').value = s.llm.model || '';
  document.getElementById('llmApiKey').value = '';
  document.getElementById('llmKeyStatus').textContent = s.llm.has_api_key ? `已保存 (${s.llm.api_key_masked})` : '未配置';
  document.getElementById('llmKeyStatus').className = 'badge ' + (s.llm.has_api_key ? 'ok' : 'warn');
  document.getElementById('llmDisableThinking').value = String(s.llm.disable_thinking !== false);

  // VLM
  document.getElementById('vlmUseLlm').checked = s.vlm.use_llm_credentials !== false;
  document.getElementById('vlmBaseUrl').value = s.vlm.base_url || '';
  document.getElementById('vlmModel').value = s.vlm.model || '';
  document.getElementById('vlmKeyStatus').textContent = s.vlm.has_api_key ? `已保存 (${s.vlm.api_key_masked})` : '未单独配置';
  toggleVlmCreds();

  // ASR
  const asrSel = document.getElementById('asrProvider');
  asrSel.innerHTML = state.presets.asr.map(p => `<option value="${p.id}">${escapeHtml(p.name)}</option>`).join('');
  asrSel.value = s.asr.provider || 'siliconflow';
  document.getElementById('asrBaseUrl').value = s.asr.base_url || '';
  document.getElementById('asrModel').value = s.asr.model || '';
  document.getElementById('asrApiKey').value = '';
  document.getElementById('asrKeyStatus').textContent = s.asr.has_api_key ? `已保存 (${s.asr.api_key_masked})` : '未配置';
  document.getElementById('asrKeyStatus').className = 'badge ' + (s.asr.has_api_key ? 'ok' : 'warn');

  // TTS
  const ttsSel = document.getElementById('ttsProvider');
  ttsSel.innerHTML = state.presets.tts.map(p => `<option value="${p.id}">${escapeHtml(p.name)}</option>`).join('');
  ttsSel.value = s.tts.provider || 'edge_tts';
  document.getElementById('ttsBaseUrl').value = s.tts.base_url || '';
  document.getElementById('ttsModel').value = s.tts.model || '';
  document.getElementById('ttsApiKey').value = '';
  document.getElementById('ttsKeyStatus').textContent = s.tts.has_api_key ? `已保存 (${s.tts.api_key_masked})` : '免 Key / 未配置';
  onTtsProviderChange();

  // Plugins & Security
  document.getElementById('pcMonitorToggle').checked = s.plugins.pc_monitor_enabled !== false;
  document.getElementById('iphonePluginToggle').checked = !!s.plugins.iphone_vision_enabled;
  document.getElementById('visionUrlInput').value = s.plugins.vision_url || 'http://127.0.0.1:8002';
  document.getElementById('logTranscriptsToggle').checked = !!s.assistant.log_transcripts;
  document.getElementById('legacyTokenBadge').textContent = s.auth.has_legacy_token ? `已启用 (${s.auth.legacy_token_masked})` : '未启用';
}

function pickLlmPreset(pid) {
  state.selectedLlmProvider = pid;
  const preset = state.presets.llm.find(p => p.id === pid);
  if (preset) {
    if (preset.base_url) document.getElementById('llmBaseUrl').value = preset.base_url;
    if (preset.default_model) document.getElementById('llmModel').value = preset.default_model;
    document.getElementById('llmModelHint').textContent = preset.models.length ? `推荐: ${preset.models.join(', ')}` : '';
  }
  document.querySelectorAll('#llmPresetCards .choice-card').forEach((el, idx) => {
    el.classList.toggle('selected', state.presets.llm[idx].id === pid);
  });
}

function toggleVlmCreds() {
  const same = document.getElementById('vlmUseLlm').checked;
  document.getElementById('vlmCustomCreds').classList.toggle('hidden', same);
}

function onAsrProviderChange() {
  const pid = document.getElementById('asrProvider').value;
  const preset = state.presets.asr.find(p => p.id === pid);
  if (preset) {
    document.getElementById('asrBaseUrl').value = preset.base_url;
    document.getElementById('asrModel').value = preset.default_model;
  }
}

function onTtsProviderChange() {
  const pid = document.getElementById('ttsProvider').value;
  const preset = state.presets.tts.find(p => p.id === pid);
  document.getElementById('ttsExtraBox').classList.toggle('hidden', pid === 'edge_tts');
  if (preset) {
    document.getElementById('ttsHintText').textContent = preset.hint;
    if (pid !== 'edge_tts' && !document.getElementById('ttsBaseUrl').value) {
      document.getElementById('ttsBaseUrl').value = preset.base_url;
      document.getElementById('ttsModel').value = preset.default_model;
    }
  }
}

async function testEngine(kind) {
  toast(`正在测试 ${kind.toUpperCase()} 连接...`, 'ok');
  const payload = { kind };
  if (kind === 'llm') {
    payload.provider = state.selectedLlmProvider;
    payload.base_url = document.getElementById('llmBaseUrl').value.trim();
    payload.model = document.getElementById('llmModel').value.trim();
    payload.api_key = document.getElementById('llmApiKey').value.trim();
  } else if (kind === 'vlm') {
    const same = document.getElementById('vlmUseLlm').checked;
    payload.provider = state.selectedLlmProvider;
    payload.base_url = same ? document.getElementById('llmBaseUrl').value.trim() : document.getElementById('vlmBaseUrl').value.trim();
    payload.model = document.getElementById('vlmModel').value.trim();
    payload.api_key = same ? document.getElementById('llmApiKey').value.trim() : document.getElementById('vlmApiKey').value.trim();
  } else if (kind === 'tts') {
    payload.provider = document.getElementById('ttsProvider').value;
    payload.base_url = document.getElementById('ttsBaseUrl').value.trim();
    payload.model = document.getElementById('ttsModel').value.trim();
    payload.api_key = document.getElementById('ttsApiKey').value.trim();
    payload.voice = (state.persona && state.persona.voice) || 'zh-CN-XiaoxiaoNeural';
  }
  try {
    const res = await api('/api/providers/test', { method: 'POST', body: JSON.stringify(payload) });
    if (res.ok) toast(`✅ ${kind.toUpperCase()} 连接成功 (${res.latency_ms}ms)`, 'ok');
    else toast(`❌ ${res.error}`, 'err');
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function saveModelSettings() {
  try {
    const res = await api('/api/settings', {
      method: 'POST',
      body: JSON.stringify({
        llm: {
          provider: state.selectedLlmProvider,
          base_url: document.getElementById('llmBaseUrl').value.trim(),
          model: document.getElementById('llmModel').value.trim(),
          api_key: document.getElementById('llmApiKey').value.trim(),
          disable_thinking: document.getElementById('llmDisableThinking').value === 'true',
        },
        vlm: {
          use_llm_credentials: document.getElementById('vlmUseLlm').checked,
          base_url: document.getElementById('vlmBaseUrl').value.trim(),
          model: document.getElementById('vlmModel').value.trim(),
          api_key: document.getElementById('vlmApiKey').value.trim(),
        },
        asr: {
          provider: document.getElementById('asrProvider').value,
          base_url: document.getElementById('asrBaseUrl').value.trim(),
          model: document.getElementById('asrModel').value.trim(),
          api_key: document.getElementById('asrApiKey').value.trim(),
        },
        tts: {
          provider: document.getElementById('ttsProvider').value,
          base_url: document.getElementById('ttsBaseUrl').value.trim(),
          model: document.getElementById('ttsModel').value.trim(),
          api_key: document.getElementById('ttsApiKey').value.trim(),
        },
      }),
    });
    state.settings = res.settings;
    await loadSettings();
    toast(res.msg || '已保存并热生效', 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
}

/* ==================== Plugins & Security ==================== */
async function loadPlugins() {
  try {
    const res = await api('/api/plugins/status');
    const pcBadge = document.getElementById('pcPluginBadge');
    pcBadge.textContent = res.pc_monitor.enabled ? '已启用' : '已暂停';
    pcBadge.className = 'badge ' + (res.pc_monitor.enabled ? 'ok' : '');
    const t = res.pc_monitor.telemetry || {};
    document.getElementById('pcTelemetryLive').innerHTML = t.available
      ? `<span class="badge">CPU ${t.cpu ?? '--'}%</span><span class="badge">内存 ${t.mem ?? '--'}%</span><span class="badge">↓ ${t.net_down ?? 0} KB/s</span><span class="badge">↑ ${t.net_up ?? 0} KB/s</span>`
      : '<span class="hint">未能读取本机 psutil 指标</span>';

    const ip = res.iphone_vision;
    const ipBadge = document.getElementById('iphonePluginBadge');
    const link = document.getElementById('openVisionLink');
    if (!ip.supported) {
      ipBadge.textContent = `仅 macOS 可用 (当前 ${res.platform})`;
      ipBadge.className = 'badge';
      document.getElementById('iphonePluginToggle').disabled = true;
      link.classList.add('hidden');
    } else if (ip.enabled && ip.online) {
      ipBadge.textContent = '已在线';
      ipBadge.className = 'badge ok';
      link.href = ip.url;
      link.classList.remove('hidden');
    } else if (ip.enabled) {
      ipBadge.textContent = '已启用 (未检测到进程)';
      ipBadge.className = 'badge warn';
      link.classList.add('hidden');
    } else {
      ipBadge.textContent = '未启用';
      ipBadge.className = 'badge';
      link.classList.add('hidden');
    }
  } catch (_) {}
}

async function savePluginSettings() {
  try {
    await api('/api/settings', {
      method: 'POST',
      body: JSON.stringify({
        plugins: {
          pc_monitor_enabled: document.getElementById('pcMonitorToggle').checked,
          iphone_vision_enabled: document.getElementById('iphonePluginToggle').checked,
          vision_url: document.getElementById('visionUrlInput').value.trim(),
        },
      }),
    });
    toast('插件设置已热生效', 'ok');
    loadPlugins();
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function changePassword() {
  try {
    const res = await api('/api/auth/change_password', {
      method: 'POST',
      body: JSON.stringify({
        old_password: document.getElementById('oldPwInput').value,
        new_password: document.getElementById('newPwInput').value,
      }),
    });
    document.getElementById('oldPwInput').value = '';
    document.getElementById('newPwInput').value = '';
    toast(res.msg, 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function saveLegacyToken() {
  const tok = document.getElementById('legacyTokenInput').value.trim();
  try {
    await api('/api/settings', {
      method: 'POST',
      body: JSON.stringify({ legacy_gateway_token: tok }),
    });
    document.getElementById('legacyTokenInput').value = '';
    toast('兼容网关令牌已更新', 'ok');
    loadSettings();
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function saveLogTranscripts() {
  await api('/api/settings', {
    method: 'POST',
    body: JSON.stringify({ assistant: { log_transcripts: document.getElementById('logTranscriptsToggle').checked } }),
  });
  toast('日志脱敏选项已更新', 'ok');
}

const consoleMenu = document.getElementById('consoleMenu');
consoleMenu.addEventListener('click', () => {
  consoleMenu.setAttribute('aria-expanded', String(consoleMenu.getAttribute('aria-expanded') !== 'true'));
});
document.querySelector('.sidebar').addEventListener('keydown', event => {
  if (event.key === 'Escape' && consoleMenu.getAttribute('aria-expanded') === 'true') {
    consoleMenu.setAttribute('aria-expanded', 'false');
    consoleMenu.focus();
  }
});
document.getElementById('refreshDevicesBtn').addEventListener('click', () => loadDevices());
document.getElementById('bindDeviceBtn').addEventListener('click', () => openBindDialog());
document.getElementById('bindFirstDeviceBtn').addEventListener('click', () => openBindDialog());
document.getElementById('deviceList').addEventListener('click', event => {
  const row = event.target.closest('[data-device-id]');
  if (!row) return;
  selectedDeviceId = row.dataset.deviceId;
  renderDevices();
});
document.getElementById('pendingActBox').addEventListener('click', event => {
  const button = event.target.closest('[data-code]');
  if (button) openBindDialog(button.dataset.code);
});
document.getElementById('actCodeInput').addEventListener('input', event => {
  event.target.value = event.target.value.replace(/\D/g, '');
  setActivationError('');
});
document.getElementById('deviceControls').addEventListener('click', event => {
  const button = event.target.closest('button[data-command]');
  if (button) handleDeviceCommand(button);
});
document.getElementById('deviceControls').addEventListener('input', event => {
  const slider = event.target;
  if (slider.type === 'range') slider.previousElementSibling.querySelector('output').value = slider.value + '%';
});
document.getElementById('deviceControls').addEventListener('change', async event => {
  const target = event.target;
  if (target.type === 'checkbox' && target.dataset.command === 'set_night_auto') {
    const deviceId = selectedDeviceId;
    const enabled = target.checked;
    target.disabled = true;
    try {
      await api(`/api/devices/${encodeURIComponent(deviceId)}`, {
        method: 'PATCH',
        body: JSON.stringify({ night_auto_theme: enabled }),
      });
      const dev = state.devices.find(d => d.device_id === deviceId);
      if (dev) {
        dev.config = { ...(dev.config || {}), night_auto_theme: enabled };
        if (dev.telemetry) dev.telemetry.night_auto_theme = enabled;
      }
      toast(enabled ? '已开启 23:00 自动深夜躺平模式' : '已关闭自动深夜躺平模式');
    } catch (err) {
      target.checked = !enabled;
      toast(err.message, 'err');
    } finally {
      target.disabled = false;
    }
    return;
  }
  const slider = target;
  if (slider.type !== 'range') return;
  const command = slider.dataset.command;
  const oldValue = slider.defaultValue;
  const value = Number(slider.value);
  const extra = command === 'set_volume' ? { volume: value } : { brightness: Math.max(20, Math.round(value * 255 / 100)) };
  const deviceId = selectedDeviceId;
  slider.disabled = true;
  try {
    await sendDevCmd(deviceId, command, extra);
    slider.defaultValue = String(value);
    toast('指令已下发');
  } catch (err) {
    slider.value = oldValue;
    slider.previousElementSibling.querySelector('output').value = oldValue + '%';
    toast(err.message, 'err');
  } finally {
    slider.disabled = false;
    if (slider.isConnected && document.activeElement === document.body) slider.focus({ preventScroll: true });
  }
});
document.getElementById('deviceWeatherForm').addEventListener('submit', event => {
  event.preventDefault();
  if (document.getElementById('mainCityQuery').value.trim()) searchCityFor('main');
});
document.getElementById('firmwareUploadForm').addEventListener('submit', event => {
  event.preventDefault();
  uploadFirmware();
});
function showScheduleImport(open, focus = false) {
  const panel = document.getElementById('scheduleImportPanel');
  const trigger = document.getElementById('openScheduleImport');
  panel.classList.toggle('hidden', !open);
  trigger.setAttribute('aria-expanded', String(open));
  if (open) {
    panel.scrollIntoView({ block: 'nearest' });
    if (focus) document.getElementById('closeScheduleImport').focus({ preventScroll: true });
  } else {
    trigger.focus();
  }
}

document.getElementById('openScheduleImport').addEventListener('click', () => showScheduleImport(true, true));
document.getElementById('closeScheduleImport').addEventListener('click', () => showScheduleImport(false));
document.getElementById('openFirmwarePushBtn').addEventListener('click', openFirmwarePushDialog);
document.getElementById('firmwareRelease').addEventListener('change', renderFirmwareTargets);
for (const [dialogId, formId, cancelId, submit] of [
  ['bindDeviceDialog', 'bindDeviceForm', 'cancelBindBtn', activateDevice],
  ['firmwarePushDialog', 'firmwarePushForm', 'cancelFirmwarePushBtn', pushLatestFirmware],
]) {
  const dialog = document.getElementById(dialogId);
  const form = document.getElementById(formId);
  const cancel = document.getElementById(cancelId);
  cancel.addEventListener('click', () => dialog.close());
  dialog.addEventListener('cancel', event => { if (cancel.disabled) event.preventDefault(); });
  form.addEventListener('submit', event => {
    event.preventDefault();
    submit();
  });
}

bootstrap();
