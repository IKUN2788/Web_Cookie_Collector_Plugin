// Background service worker: periodic token collection and file updates

const CONFIG_DEFAULT = {
  enabled: true,
  intervalMinutes: 1,
  sitePattern: 'https://beyond.sf-express.com/*',
  targetUrl: 'https://beyond.sf-express.com/kacs/macorOrder/orderManage',
  // 写入到“浏览器默认下载目录”的当前路径（根目录）
  jsonFilename: 'cookie.json',
  logFilename: 'token_update_log.txt',
  tokenKey: 'token',
};

const LOCAL_SERVICE_INGEST = 'http://127.0.0.1:8011/ingest';

chrome.runtime.onInstalled.addListener(async () => {
  const stored = await chrome.storage.local.get('autoCfg');
  if (!stored.autoCfg) {
    await chrome.storage.local.set({ autoCfg: CONFIG_DEFAULT, logs: [] });
  }
  await ensureAlarm();
});

chrome.runtime.onStartup.addListener(async () => {
  await ensureAlarm();
});

async function ensureAlarm() {
  const { autoCfg } = await chrome.storage.local.get('autoCfg');
  if (!autoCfg?.enabled) {
    await chrome.alarms.clear('autoCollect');
    return;
  }
  await chrome.alarms.create('autoCollect', { periodInMinutes: autoCfg.intervalMinutes || 1 });
}

chrome.alarms.onAlarm.addListener(async (alarm) => {
  if (alarm.name !== 'autoCollect') return;
  try {
    const cfgWrap = await chrome.storage.local.get('autoCfg');
    const cfg = cfgWrap.autoCfg || CONFIG_DEFAULT;
    const tabs = await chrome.tabs.query({ url: [cfg.sitePattern] });
    const tab = tabs[0];
    if (!tab) {
      // 页面不在打开状态时不打扰用户，直接跳过
      return;
    }

    const data = await collectAll(tab, cfg);
    await copyToClipboard(JSON.stringify(data, null, 2));
    await persistArchive(data, cfg.jsonFilename);
    await appendLog(data, cfg.logFilename, cfg.tokenKey);
    await pushToLocalService(data);
  } catch (e) {
    console.warn('autoCollect error:', e);
  }
});

// 处理来自弹窗的立即持久化请求
chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  (async () => {
    try {
      if (msg && msg.type === 'persistArchiveNow' && msg.data) {
        const cfgWrap = await chrome.storage.local.get('autoCfg');
        const cfg = cfgWrap.autoCfg || CONFIG_DEFAULT;
        const archiveId = await persistArchive(msg.data, cfg.jsonFilename);
        const logId = await appendLog(msg.data, cfg.logFilename, cfg.tokenKey);
        const jsonPath = await resolveDownloadPath(archiveId);
        const logPath = await resolveDownloadPath(logId);
        sendResponse({ ok: true, jsonPath, logPath });
        return;
      }
      if (msg && msg.type === 'pushToLocalNow' && msg.data) {
        await pushToLocalService(msg.data);
        sendResponse({ ok: true });
        return;
      }
    } catch (e) {
      console.warn('persistArchiveNow failed:', e);
      sendResponse({ ok: false, error: String(e) });
    }
  })();
  return true; // keep channel open
});

async function collectAll(tab, cfg) {
  let cookies = [];
  try {
    cookies = await chrome.cookies.getAll({ url: tab.url });
  } catch (_) {}

  const scan = await chrome.scripting.executeScript({
    target: { tabId: tab.id },
    func: (tokenKey) => {
      const keyHints = [
        /token/i, /auth/i, /jwt/i, /access/i, /refresh/i, /session/i,
        /api[_-]?key/i, /bearer/i, /csrf/i, /xsrf/i,
      ];
      const jwt = /^[A-Za-z0-9-_]+\.[A-Za-z0-9-_]+\.[A-Za-z0-9-_]+$/;
      const bearer = /^Bearer\s+([^\s]+)$/i;
      const hexLong = /^[a-f0-9]{32,}$/i;
      const base64ish = /^[A-Za-z0-9+/=]{32,}$/;
      const looksLikeToken = (v) => v && (
        jwt.test(v) || bearer.test(v) || hexLong.test(v) || base64ish.test(v)
      );

      const collectStorage = (storage) => {
        const results = [];
        try {
          for (let i = 0; i < storage.length; i++) {
            const key = storage.key(i);
            const value = storage.getItem(key) || '';
            if (keyHints.some(r => r.test(key)) || looksLikeToken(value) || key === tokenKey) {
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
    args: [cfg.tokenKey],
  });

  const pageScan = scan && scan[0] && scan[0].result || { localStorage: [], sessionStorage: [], meta: [], inputs: [] };
  const fromCookies = extractTokensFromCookies(cookies);
  const data = {
    site: { url: tab.url, origin: new URL(tab.url).origin },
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

function extractTokensFromCookies(cookies) {
  const keyHints = [
    /token/i, /auth/i, /jwt/i, /access/i, /refresh/i, /session/i,
    /api[_-]?key/i, /bearer/i, /csrf/i, /xsrf/i,
  ];
  const jwt = /^[A-Za-z0-9-_]+\.[A-Za-z0-9-_]+\.[A-Za-z0-9-_]+$/;
  const bearer = /^Bearer\s+([^\s]+)$/i;
  const hexLong = /^[a-f0-9]{32,}$/i;
  const base64ish = /^[A-Za-z0-9+/=]{32,}$/;
  const looksLikeToken = (v) => v && (
    jwt.test(v) || bearer.test(v) || hexLong.test(v) || base64ish.test(v)
  );
  return cookies
    .filter(c => keyHints.some(r => r.test(c.name)) || looksLikeToken(c.value))
    .map(c => ({ name: c.name, value: c.value }));
}

async function copyToClipboard(text) {
  // 使用 Offscreen document 以便在无用户手势下写剪贴板
  const OFFSCREEN_URL = chrome.runtime.getURL('src/offscreen.html');
  const existing = await chrome.offscreen.hasDocument ? chrome.offscreen.hasDocument() : false;
  if (!existing) {
    try {
      await chrome.offscreen.createDocument({
        url: OFFSCREEN_URL,
        reasons: ['CLIPBOARD'],
        justification: 'Periodic copy token JSON to clipboard',
      });
    } catch (e) {
      // 某些版本不支持offscreen，忽略复制失败
      console.warn('offscreen create failed:', e);
      return;
    }
  }
  try {
    await chrome.runtime.sendMessage({ type: 'copy', text });
  } catch (e) {
    console.warn('clipboard copy failed:', e);
  }
}

const MAX_RECORDS = 2000;
function fmt(ts = new Date()) {
  const pad = (n) => String(n).padStart(2, '0');
  const y = ts.getFullYear();
  const m = pad(ts.getMonth() + 1);
  const d = pad(ts.getDate());
  const hh = pad(ts.getHours());
  const mm = pad(ts.getMinutes());
  const ss = pad(ts.getSeconds());
  return `${y}-${m}-${d} ${hh}:${mm}:${ss}`;
}

async function persistArchive(data, filename) {
  const store = await chrome.storage.local.get('jsonArchive');
  const archive = store.jsonArchive || { records: [] };
  archive.records.push({ time: fmt(new Date()), data });
  if (archive.records.length > MAX_RECORDS) {
    archive.records.splice(0, archive.records.length - MAX_RECORDS);
  }
  await chrome.storage.local.set({ jsonArchive: archive });

  const url = 'data:application/json;charset=utf-8,' + encodeURIComponent(JSON.stringify(archive, null, 2));
  try {
    const id = await chrome.downloads.download({
      url,
      filename,
      saveAs: false,
      conflictAction: 'overwrite',
    });
    return id;
  } catch (e) {
    console.warn('download(archive) failed:', e);
    return null;
  }
}

async function appendLog(data, filename, tokenKey) {
  const logsWrap = await chrome.storage.local.get('logs');
  const logs = logsWrap.logs || [];
  const tokenEntry = findToken(data, tokenKey);
  const ts = new Date().toISOString().replace('T', ' ').replace('Z', '');
  logs.push(`[${ts}] token=${tokenEntry?.value || 'N/A'}`);
  if (logs.length > 500) logs.splice(0, logs.length - 500);
  await chrome.storage.local.set({ logs });
  const content = logs.join('\n') + '\n';
  const url = 'data:text/plain;charset=utf-8,' + encodeURIComponent(content);
  try {
    const id = await chrome.downloads.download({
      url,
      filename,
      saveAs: false,
      conflictAction: 'overwrite',
    });
    return id;
  } catch (e) {
    console.warn('download(log) failed:', e);
    return null;
  }
}

function findToken(data, tokenKey) {
  // 优先 sessionStorage 中的指定键
  const sessionHit = (data.tokens.fromSessionStorage || []).find(x => x.key === tokenKey);
  if (sessionHit) return sessionHit;
  const localHit = (data.tokens.fromLocalStorage || []).find(x => x.key === tokenKey);
  if (localHit) return localHit;
  // 其次根据通用线索
  const cookieHit = (data.tokens.fromCookies || [])[0];
  return cookieHit || null;
}

async function resolveDownloadPath(id) {
  if (!id && id !== 0) return null;
  try {
    const [info] = await chrome.downloads.search({ id });
    return info?.filename || null;
  } catch (e) {
    return null;
  }
}

async function pushToLocalService(data) {
  try {
    await fetch(LOCAL_SERVICE_INGEST, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    });
  } catch (e) {
    // 本地服务可能未启动，忽略错误，避免打扰用户
    console.warn('pushToLocalService failed:', e);
  }
}