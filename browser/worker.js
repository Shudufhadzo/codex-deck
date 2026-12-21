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
    color: ['ON', 'IMG', 'F3'].includes(text) ? '#176455' : '#804033',
  });
  await chrome.action.setBadgeText({ tabId, text });
  await chrome.action.setTitle({ tabId, title });
}
// This menu opts in for just the selected conversation until stop or navigation.
chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({
    id: 'follow-images',
    contexts: ['action'],
    title: 'Follow with image previews in Codex Deck',
  });
});
chrome.contextMenus.onClicked.addListener((item, tab) => {
  if (item.menuItemId === 'follow-images' && tab) return start(tab, true);
});
chrome.action.onClicked.addListener((tab) => start(tab, false));
async function start(tab, imagePreviews) {
  // A click on a project landing page saves only that project's visible title and path.
  try {
    const url = new URL(tab.url);
    if (
      !imagePreviews && url.origin === 'https://chatgpt.com' &&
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
    await chrome.scripting.executeScript({
      target: { tabId: tab.id }, args: [id, imagePreviews], func: follow,
    });
  } catch {
    await badge(tab.id, '!', 'Reload the chat and try again.');
  }
}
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
      if (message.imagePreviews === true)
        badge(tabId, 'IMG', 'Following with assistant image previews in Codex Deck. Click to stop.');
      else badge(tabId, 'ON', 'Following in Codex Deck. Click to stop.');
      reply(result);
    })
    .catch(() => {
      badge(tabId, '!', 'Check the Codex Deck installation. Click to try again.');
      reply({ ok: false });
    });
  return true;
});
function follow(id, imagePreviews = false) {
  if (globalThis.deckFollow) {
    const same = globalThis.deckFollow.id === id;
    const toggleOff = same && !imagePreviews;
    globalThis.deckFollow.stop(toggleOff);
    if (toggleOff) return;
  }
  let timer,
    last = '',
    sending = false;
  const watching = new AbortController();
  function stop(notify = true) {
    clearInterval(timer);
    watching.abort();
    if (globalThis.deckFollow?.stop === stop) delete globalThis.deckFollow;
    if (notify) chrome.runtime.sendMessage({ stop: true }).catch(() => {});
  }
  const visible = (node) =>
    node && node.getClientRects().length &&
    !node.closest('[aria-hidden="true"],[hidden],[inert]') &&
    (!node.checkVisibility || node.checkVisibility({ visibilityProperty: true, opacityProperty: true }));
  // Never copy an image URL, issue a fetch or try to read a tainted canvas.
  const thumbnails = new WeakMap();
  function thumbnail(image) {
    if (thumbnails.has(image)) return thumbnails.get(image);
    const w = image.naturalWidth, h = image.naturalHeight;
    if (!w || !h || w * h > 33_554_432) return null;
    let result = null;
    try {
      const canvas = document.createElement('canvas');
      for (const size of [512, 320]) {
        const ratio = Math.min(1, size / w, size / h);
        canvas.width = Math.max(1, Math.round(w * ratio));
        canvas.height = Math.max(1, Math.round(h * ratio));
        const ctx = canvas.getContext('2d');
        ctx.fillStyle = '#fff';
        ctx.fillRect(0, 0, canvas.width, canvas.height);
        ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
        const data = canvas.toDataURL('image/jpeg', 0.78);
        if (data.startsWith('data:image/jpeg;base64,') && data.length <= 112000) {
          result = data;
          break;
        }
      }
    } catch {
      // Unreadable images remain in the source chat. Keep following its text.
    }
    thumbnails.set(image, result);
    image.addEventListener('load', () => thumbnails.delete(image), {
      once: true, signal: watching.signal,
    });
    return result;
  }
  function addPreviews(nodes, page) {
    // The host accepts at most 800,000 bytes including title, text and questions.
    // Reserve extra space for array syntax and source-chat hints.
    let remaining = 780000 - new TextEncoder().encode(JSON.stringify(page)).length;
    let attempts = 8;
    const seen = new Set();
    for (let i = nodes.length - 1; i >= 0; i--) {
      const msg = page.messages[i];
      if (msg.role !== 'assistant') continue;
      let omitted = false;
      for (const image of nodes[i].querySelectorAll('img')) {
        if (!image.complete || !visible(image) || image.closest('form,[contenteditable]')) continue;
        const rect = image.getBoundingClientRect();
        if (
          rect.width < 48 || rect.height < 48 || rect.bottom <= 0 || rect.right <= 0 ||
          rect.left >= innerWidth || rect.top >= innerHeight
        ) continue;
        const data = seen.size < 4 && attempts-- > 0 ? thumbnail(image) : null;
        if (!data || data.length > remaining) {
          omitted = true;
          continue;
        }
        if (seen.has(data)) continue;
        seen.add(data);
        remaining -= data.length;
        (msg.images ??= []).push(data);
      }
      if (omitted) {
        const hint = '[Image available in ChatGPT · /open]';
        msg.text = [msg.text.slice(0, 9999 - hint.length), hint].filter(Boolean).join('\n');
      }
    }
  }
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
    ].slice(-12).filter(visible);
    const questions = questionCards();
    const page = {
      id,
      title: document.title.slice(0, 120),
      messages: nodes.map((n) => ({
        role: n.dataset.messageAuthorRole,
        text: n.innerText.trim().slice(0, 10000),
      })),
      questions,
    };
    if (imagePreviews) {
      page.imagePreviews = true;
      addPreviews(nodes, page);
    }
    page.messages = page.messages.filter((msg) => msg.text || msg.images?.length);
    page.cleared = !page.messages.length && !questions.length;
    if (page.cleared && (!last || (!imagePreviews && !JSON.parse(last).questions.length))) return;
    const encoded = JSON.stringify(page);
    if (encoded === last) return;
    sending = true;
    try {
      const r = await chrome.runtime.sendMessage(page);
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
