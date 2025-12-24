// Offscreen page: handles clipboard write via runtime messages

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg && msg.type === 'copy') {
    (async () => {
      try {
        await navigator.clipboard.writeText(String(msg.text || ''));
        sendResponse({ ok: true });
      } catch (e) {
        console.warn('offscreen clipboard write failed:', e);
        sendResponse({ ok: false, error: String(e) });
      }
    })();
    return true; // keep message channel open for async
  }
});