// An explicit toolbar click grants access only to this tab. No content script
// runs on browser startup and no login information or cookies are requested.
const host = 'local.codex_deck.follow';
function conversation(url) {
  try {
    const u = new URL(url);
    const match = u.pathname.match(/\/c\/([a-f0-9-]{36})\/?$/i);
    return u.origin === 'https://chatgpt.com' && match ? match[1] : null;
  } catch {
    return null;
  }
}
async function badge(tabId, text, title) {
  await chrome.action.setBadgeBackgroundColor({
    tabId,
    color: text === 'ON' ? '#176455' : '#804033',
  });
  await chrome.action.setBadgeText({ tabId, text });
  await chrome.action.setTitle({ tabId, title });
}
chrome.action.onClicked.addListener(async (tab) => {
  const id = conversation(tab.url);
  if (!id) return badge(tab.id, '?', 'Select a saved chat on chatgpt.com first.');
  try {
    await chrome.scripting.executeScript({ target: { tabId: tab.id }, args: [id], func: follow });
  } catch {
    await badge(tab.id, '!', 'Reload the chat and try again.');
  }
});
chrome.runtime.onMessage.addListener((message, sender, reply) => {
  if (!sender.tab || sender.id !== chrome.runtime.id || sender.frameId !== 0) return;
  const tabId = sender.tab.id;
  if (message.stop) {
    badge(tabId, '', 'Follow this conversation in Codex Deck');
    reply({ ok: true });
    return;
  }
  if (
    !message.id ||
    message.id !== conversation(sender.url) ||
    message.id !== conversation(sender.tab.url)
  )
    return;
  chrome.runtime
    .sendNativeMessage(host, message)
    .then((result) => {
      if (!result?.ok) throw Error('Native connection failed');
      badge(tabId, 'ON', 'Following in Codex Deck. Click to stop.');
      reply(result);
    })
    .catch(() => {
      badge(tabId, '!', 'Check the Codex Deck installation. Click to try again.');
      reply({ ok: false });
    });
  return true;
});
function follow(id) {
  if (globalThis.deckFollow) {
    const same = globalThis.deckFollow.id === id;
    globalThis.deckFollow.stop();
    if (same) return;
  }
  let timer,
    last = '',
    sending = false;
  function stop(notify = true) {
    clearInterval(timer);
    delete globalThis.deckFollow;
    if (notify) chrome.runtime.sendMessage({ stop: true }).catch(() => {});
  }
  async function read() {
    if (!location.pathname.endsWith('/c/' + id) && !location.pathname.endsWith('/c/' + id + '/'))
      return stop();
    if (sending) return;
    const nodes = [
      ...document.querySelectorAll(
        'main [data-message-author-role="user"],main [data-message-author-role="assistant"]',
      ),
    ];
    const messages = nodes
      .slice(-12)
      .filter((n) => n.getClientRects().length && !n.closest('[aria-hidden="true"]'))
      .map((n) => ({
        role: n.dataset.messageAuthorRole,
        text: n.innerText.trim().slice(0, 10000),
      }))
      .filter((m) => m.text);
    if (!messages.length) return;
    const encoded = JSON.stringify(messages);
    if (encoded === last) return;
    sending = true;
    try {
      const r = await chrome.runtime.sendMessage({
        id,
        title: document.title.slice(0, 120),
        messages,
      });
      if (!r?.ok) return stop(false);
      last = encoded;
    } catch {
      stop(false);
    } finally {
      sending = false;
    }
  }
  globalThis.deckFollow = { id, stop };
  timer = setInterval(read, 3500);
  read();
}
