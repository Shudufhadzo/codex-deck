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
    querySelectorAll: () => [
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
  await click(tab);
  assert.equal(tick, null);
  console.log(
    'Browser simulation passed for opt-in, host ID, visible text, changes, duplicate suppression and stop.',
  );
}
run().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
