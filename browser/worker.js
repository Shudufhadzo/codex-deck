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
    color: text === 'ON' || text === 'F3' ? '#176455' : '#804033',
  });
  await chrome.action.setBadgeText({ tabId, text });
  await chrome.action.setTitle({ tabId, title });
}
chrome.action.onClicked.addListener(async (tab) => {
  // A click on a project landing page saves only that project's visible title and path.
  try {
    const url = new URL(tab.url);
    if (
      url.origin === 'https://chatgpt.com' &&
      /^\/g\/g-p-[a-f0-9]{32}(?:-[\w-]+)?\/project\/?$/.test(url.pathname)
    ) {
      const title = (tab.title || '').replace(/^ChatGPT\s*[-–—]\s*|\s*[-–—]\s*ChatGPT$/gi, '');
      const result = await chrome.runtime.sendNativeMessage(host, {
        projectPath: url.pathname,
        title: title.trim().slice(0, 160),
      });
      if (!result?.ok) throw Error('Project could not be saved');
      return badge(tab.id, 'F3', 'Saved a ChatGPT project shortcut in Codex Deck.');
    }
  } catch {
    return badge(tab.id, '!', 'Open the ChatGPT project page and check the Deck connection.');
  }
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
  const visible = (node) =>
    node && node.getClientRects().length &&
    !node.closest('[aria-hidden="true"],[hidden],[inert]') &&
    (!node.checkVisibility || node.checkVisibility({ visibilityProperty: true, opacityProperty: true }));
  function questionCards() {
    // Limit collection to displayed prompts and option labels. Never read form values.
    const cards = document.querySelectorAll(
      'main [data-testid*="request-user-input"],main [data-testid*="request_user_input"],' +
        'main [data-testid*="follow-up-question"],main [data-testid="question-card"],' +
        'main [data-question-id],main [role="radiogroup"][aria-label],' +
        'main fieldset:has(input[type="radio"])',
    );
    const questions = [];
    for (const card of cards) {
      if (!visible(card) || card.matches('[aria-disabled="true"],[disabled],[data-answered="true"]'))
        continue;
      const heading = card.querySelector(
        '[data-question-title],[data-testid*="question-title"],legend,[role="heading"],h2,h3,h4,p',
      );
      const title = (visible(heading) ? heading.innerText : card.getAttribute('aria-label'))
        ?.trim().slice(0, 4000);
      if (!title || questions.some((q) => q.title === title)) continue;
      const options = [];
      const choices = card.querySelectorAll(
        '[role="radio"],label:has(input[type="radio"]),[data-testid*="option"],button,[role="button"]',
      );
      for (const choice of choices) {
        if (!visible(choice) || choice.matches(':disabled,[aria-disabled="true"],[type="submit"]'))
          continue;
        const label = choice.innerText.trim().slice(0, 1000);
        if (!label || /^(submit|send|skip|next|back|dismiss|cancel|continue)$/i.test(label)) continue;
        if (!options.includes(label)) options.push(label);
        if (options.length === 12) break;
      }
      questions.push({ title, options });
      if (questions.length === 8) break;
    }
    return questions;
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
      .filter(visible)
      .map((n) => ({
        role: n.dataset.messageAuthorRole,
        text: n.innerText.trim().slice(0, 10000),
      }))
      .filter((m) => m.text);
    const questions = questionCards();
    const cleared = !messages.length && !questions.length;
    if (cleared && (!last || !JSON.parse(last).questions.length)) return;
    const encoded = JSON.stringify({ messages, questions });
    if (encoded === last) return;
    sending = true;
    try {
      const r = await chrome.runtime.sendMessage({
        id,
        title: document.title.slice(0, 120),
        messages,
        questions,
        cleared,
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
