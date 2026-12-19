/* Local-only browser flow test using a minimal DOM and simulated native bridge. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const crypto = require('node:crypto');
const manifest = JSON.parse(fs.readFileSync('browser/manifest.json'));
const id = crypto
  .createHash('sha256')
  .update(Buffer.from(manifest.key, 'base64'))
  .digest('hex')
  .slice(0, 32)
  .replace(/./g, (c) => String.fromCharCode(97 + parseInt(c, 16)));
assert.ok(fs.readFileSync('follow.py', 'utf8').includes(id));
let click,
  receive,
  tick,
  badge,
  data = [];
let tab = { id: 1, url: 'https://chatgpt.com/c/00000000-0000-4000-8000-000000000003' };
let sample = 'part 1';
let cards = [];
function node(innerText, visible = true) {
  return {
    innerText, getClientRects: () => (visible ? [{}] : []),
    closest: () => null, getAttribute: () => null,
    matches: () => false, querySelectorAll: () => [],
  };
}
function card(visible) {
  return {
    ...node('Which build? Stable Preview', visible),
    querySelector: () => node('Which build?'),
    querySelectorAll: () => [node('Stable'), node('Preview'), node('hidden', false)],
  };
}
let context = {
  chrome: {
    action: {
      onClicked: { addListener: (fn) => (click = fn) },
      setBadgeBackgroundColor: async () => {},
      setBadgeText: async ({ text }) => (badge = text),
      setTitle: async () => {},
    },
    scripting: { executeScript: async ({ func, args }) => func(...args) },
    runtime: {
      id,
      onMessage: { addListener: (fn) => (receive = fn) },
      sendMessage: (msg) =>
        new Promise((resolve) => receive(msg, { tab, url: tab.url, frameId: 0, id }, resolve)),
      sendNativeMessage: async (host, page) => {
        assert.equal(host, 'local.codex_deck.follow');
        data.push(page);
        return { ok: true };
      },
    },
  },
  URL,
  location: new URL(tab.url),
  document: {
    title: 'sample',
    querySelectorAll: (selector) => !selector.includes('data-message-author-role') ? cards : [
      {
        dataset: { messageAuthorRole: 'assistant' },
        getClientRects: () => [{}],
        closest: () => null,
        innerText: sample,
      },
      {
        dataset: { messageAuthorRole: 'user' },
        getClientRects: () => [],
        closest: () => null,
        innerText: 'hidden',
      },
    ],
  },
  setInterval: (fn) => (tick = fn),
  clearInterval: () => (tick = null),
};
vm.runInNewContext(fs.readFileSync('browser/worker.js', 'utf8'), context);
async function run() {
  await click({ id: 1, url: 'https://example.org/c/00000000-0000-4000-8000-000000000003' });
  assert.equal(data.length, 0);
  await click(tab);
  await new Promise(setImmediate);
  assert.equal(badge, 'ON');
  assert.equal(data.length, 1);
  assert.equal(data[0].messages.length, 1);
  await tick();
  assert.equal(data.length, 1);
  sample = 'part 2';
  await tick();
  assert.equal(data.length, 2);
  cards = [card(false)];
  await tick();
  assert.equal(data.length, 2);
  cards.push(card(true));
  await tick();
  assert.equal(data.length, 3);
  assert.deepEqual(JSON.parse(JSON.stringify(data.at(-1).questions)), [
    { title: 'Which build?', options: ['Stable', 'Preview'] },
  ]);
  await tick();
  assert.equal(data.length, 3);
  cards = [];
  await tick();
  assert.equal(data.length, 4);
  assert.equal(data.at(-1).questions.length, 0);
  await click(tab);
  assert.equal(tick, null);
  const projectPath = '/g/g-p-0123456789abcdef0123456789abcdef-demo/project';
  await click({ ...tab, url: 'https://example.org' + projectPath });
  assert.equal(data.length, 4);
  await click({ ...tab, url: 'https://chatgpt.com' + projectPath + '?private=omit', title: 'Demo - ChatGPT' });
  assert.equal(badge, 'F3');
  assert.deepEqual(JSON.parse(JSON.stringify(data.at(-1))), { projectPath, title: 'Demo' });
  console.log(
    'Browser simulation passed for opt-in, host ID, visible text, question cards, removal, duplicate suppression, stop and project shortcuts.',
  );
}
run().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
