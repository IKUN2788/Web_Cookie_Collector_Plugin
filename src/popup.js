/*
 * Cookie & Token Getter - Popup Script (MV3)
 */

const els = {
  origin: document.getElementById('origin'),
  copyAllBtn: document.getElementById('copyAllBtn'),
  status: document.getElementById('status'),
  summary: document.getElementById('summary'),
  output: document.getElementById('output'),
};

function setStatus(text, type = 'info') {
  els.status.textContent = text || '';
  els.status.className = `status ${type}`;
}

async function getActiveTab() {
  const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  return tab;
}

function originPatternFromUrl(url) {
  const u = new URL(url);
  return `${u.origin}/*`;
}

async function ensureHostPermission(url) {
  const originPattern = originPatternFromUrl(url);
  const has = await chrome.permissions.contains({ origins: [originPattern] });
  if (has) return true;
  try {
    const granted = await chrome.permissions.request({ origins: [originPattern] });
    return !!granted;
  } catch (e) {
    console.warn('Host permission request error:', e);
    return false;
  }
}

async function collectCookies(url) {
  try {
    const cookies = await chrome.cookies.getAll({ url });
    return cookies.map(c => ({
      name: c.name,
      value: c.value,
      domain: c.domain,
      path: c.path,
      secure: c.secure,
      httpOnly: c.httpOnly,
      sameSite: c.sameSite,
      expirationDate: c.expirationDate || null,
    }));
  } catch (e) {
    console.warn('collectCookies error:', e);
    return [];
  }
}

async function scanPageForTokens(tabId) {
  const injection = await chrome.scripting.executeScript({
    target: { tabId },
    func: () => {
      const keyHints = [
        /token/i, /auth/i, /jwt/i, /access/i, /refresh/i, /session/i,
        /api[_-]?key/i, /bearer/i, /csrf/i, /xsrf/i,
      ];
      const jwt = /^[A-Za-z0-9-_]+\.[A-Za-z0-9-_]+\.[A-Za-z0-9-_]+$/;
      const bearer = /^Bearer\s+([^\s]+)$/i;
      const hexLong = /^[a-f0-9]{32,}$/i;
      const base64ish = /^[A-Za-z0-9+/=]{32,}$/;

      const looksLikeToken = (v) => {
        if (!v || typeof v !== 'string') return false;
        return jwt.test(v) || bearer.test(v) || hexLong.test(v) || base64ish.test(v);
      };

      const collectStorage = (storage) => {
        const results = [];
        try {
          for (let i = 0; i < storage.length; i++) {
            const key = storage.key(i);
            const value = storage.getItem(key) || '';
            if (keyHints.some(r => r.test(key)) || looksLikeToken(value)) {
              results.push({ key, value });
            }
          }
        } catch (_) {}
        return results;
      };

      const local = collectStorage(localStorage);
      const session = collectStorage(sessionStorage);

      const metas = Array.from(document.querySelectorAll('meta'))
        .map(m => ({
          name: m.getAttribute('name') || m.getAttribute('property') || '',
          content: m.getAttribute('content') || '',
        }))
        .filter(x => (x.name && keyHints.some(r => r.test(x.name))) || looksLikeToken(x.content));

      const inputs = Array.from(document.querySelectorAll('input'))
        .map(inp => ({
          name: inp.getAttribute('name') || inp.getAttribute('id') || '',
          value: inp.value || inp.getAttribute('value') || '',
        }))
        .filter(x => (x.name && keyHints.some(r => r.test(x.name))) || looksLikeToken(x.value));

      return { localStorage: local, sessionStorage: session, meta: metas, inputs };
    },
  });

  const result = injection && injection[0] && injection[0].result;
  return result || { localStorage: [], sessionStorage: [], meta: [], inputs: [] };
}

function extractTokensFromCookies(cookies) {
  const keyHints = [
    /token/i, /auth/i, /jwt/i, /access/i, /refresh/i, /session/i,
    /api[_-]?key/i, /bearer/i, /csrf/i, /xsrf/i,
  ];
  const jwt = /^[A-Za-z0-9-_]+\.[A-Za-z0-9-_]+\.[A-Za-z0-9-_]+$/;
  const bearer = /^Bearer\s+([^\s]+)$/i;
  const hexLong = /^[a-f0-9]{32,}$/i;
  const base64ish = /^[A-Za-z0-9+/=]{32,}$/;
  const looksLikeToken = (v) => {
    if (!v || typeof v !== 'string') return false;
    return jwt.test(v) || bearer.test(v) || hexLong.test(v) || base64ish.test(v);
  };

  return cookies
    .filter(c => keyHints.some(r => r.test(c.name)) || looksLikeToken(c.value))
    .map(c => ({ name: c.name, value: c.value }));
}

function buildSummary(data) {
  const cookieCount = data.cookies.length;
  const tokenCount = (
    data.tokens.fromCookies.length +
    data.tokens.fromLocalStorage.length +
    data.tokens.fromSessionStorage.length +
    data.tokens.fromMetaTags.length +
    data.tokens.fromInputs.length
  );
  return `Cookie：${cookieCount} 项 ｜ Token线索：${tokenCount} 项`;
}

async function collectAll(tab) {
  const site = { url: tab.url, origin: new URL(tab.url).origin };

  let cookies = [];
  const permissionOk = await ensureHostPermission(tab.url);
  if (!permissionOk) {
    setStatus('未授予站点权限，Cookie采集将跳过。', 'warn');
  } else {
    cookies = await collectCookies(tab.url);
  }

  const pageScan = await scanPageForTokens(tab.id);

  const fromCookies = extractTokensFromCookies(cookies);
  const data = {
    site,
    timestamp: new Date().toISOString(),
    cookies,
    tokens: {
      fromCookies,
      fromLocalStorage: pageScan.localStorage,
      fromSessionStorage: pageScan.sessionStorage,
      fromMetaTags: pageScan.meta,
      fromInputs: pageScan.inputs,
    },
  };

  return data;
}

function render(data) {
  els.summary.textContent = buildSummary(data);
  els.output.textContent = JSON.stringify(data, null, 2);
}

async function updateOrigin() {
  const tab = await getActiveTab();
  els.origin.textContent = new URL(tab.url).origin;
}

async function handleCopyAll() {
  setStatus('采集中…');
  try {
    const tab = await getActiveTab();
    const data = await collectAll(tab);
    render(data);
    const text = JSON.stringify(data, null, 2);
    await navigator.clipboard.writeText(text);
    // 复制后立即通知后台将数据推送到本地服务（不触发任何保存对话框）
    try {
      const resp = await chrome.runtime.sendMessage({ type: 'pushToLocalNow', data });
      if (resp && resp.ok) {
        setStatus('已复制，并推送到本地服务 ✅', 'ok');
      } else {
        setStatus('已复制（本地服务未接收）', 'warn');
      }
    } catch (_) {
      setStatus('已复制（本地服务未接收）', 'warn');
    }
  } catch (e) {
    console.error(e);
    setStatus('采集或复制失败，请重试。', 'error');
  }
}

function init() {
  updateOrigin();
  els.copyAllBtn.addEventListener('click', handleCopyAll);
}

document.addEventListener('DOMContentLoaded', init);