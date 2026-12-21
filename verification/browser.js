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
assert.ok(manifest.permissions.includes('contextMenus'));
assert.ok(!manifest.host_permissions);
let click,
  install,
  menu,
  menuClick,
  receive,
  tick,
  badge,
  data = [];
let tab = { id: 1, url: 'https://chatgpt.com/c/00000000-0000-4000-8000-000000000003' };
let sample = 'part 1';
let cards = [];
let pictures = [];
let draws = 0;
const thumbnail = 'data:image/jpeg;base64,/9j/AAAB/9k=';
function picture(encoded, visible = true) {
  return {
    ...node('', visible),
    complete: true,
    addEventListener: () => {},
    naturalWidth: 1400, naturalHeight: 900,
    getBoundingClientRect: () => ({ width: 450, height: 300, left: 0, right: 450, top: 0, bottom: 300 }),
    encoded,
    get src() { throw Error('Should never read an image URL'); },
  };
}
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
    contextMenus: {
      create: (entry) => (menu = entry),
      onClicked: { addListener: (fn) => (menuClick = fn) },
    },
    action: {
      onClicked: { addListener: (fn) => (click = fn) },
      setBadgeBackgroundColor: async () => {},
      setBadgeText: async ({ text }) => (badge = text),
      setTitle: async () => {},
    },
    scripting: { executeScript: async ({ func, args }) => func(...args) },
    runtime: {
      id,
      onInstalled: { addListener: (fn) => (install = fn) },
      onMessage: { addListener: (fn) => (receive = fn) },
      sendMessage: (msg) =>
        new Promise((resolve) => receive(msg, { tab, url: tab.url, frameId: 0, id }, resolve)),
      sendNativeMessage: async (host, page) => {
        assert.equal(host, 'local.codex_deck.follow');
        assert.ok(Buffer.byteLength(JSON.stringify(page)) <= 800000);
        data.push(page);
        return { ok: true };
      },
    },
  },
  URL,
  AbortController,
  TextEncoder,
  innerWidth: 1200,
  innerHeight: 800,
  location: new URL(tab.url),
  document: {
    title: 'sample',
    createElement: (name) => {
      assert.equal(name, 'canvas');
      let source;
      return {
        getContext: () => ({
          drawImage: (img) => { draws++; source = img; },
          fillRect: () => {},
        }),
        toDataURL(type) {
          assert.ok(this.width <= 512 && this.height <= 512);
          assert.equal(type, 'image/jpeg');
          if (source.encoded === 'cross-origin') throw Error('tainted canvas');
          return source.encoded;
        },
      };
    },
    querySelectorAll: (selector) => !selector.includes('data-message-author-role') ? cards : [
      {
        dataset: { messageAuthorRole: 'assistant' },
        getClientRects: () => [{}],
        closest: () => null,
        innerText: sample,
        querySelectorAll: () => pictures,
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
  install();
  assert.equal(menu.contexts[0], 'action');
  pictures = [picture(thumbnail)];
  await click({ id: 1, url: 'https://example.org/c/00000000-0000-4000-8000-000000000003' });
  assert.equal(data.length, 0);
  await click(tab);
  await new Promise(setImmediate);
  assert.equal(badge, 'ON');
  assert.equal(data.length, 1);
  assert.equal(data[0].messages.length, 1);
  assert.equal(draws, 0);
  assert.equal(data[0].messages[0].images, undefined);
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
  await menuClick({ menuItemId: menu.id }, { id: 3, url: 'https://example.org/' });
  assert.equal(data.length, 5);
  sample = '';
  const offscreen = picture(thumbnail);
  offscreen.getBoundingClientRect = () => ({ width: 450, height: 300, top: 820 });
  const inForm = picture(thumbnail);
  inForm.closest = (selector) => selector.includes('form') ? {} : null;
  pictures = [picture(thumbnail), picture('cross-origin'), picture(thumbnail, false), offscreen, inForm];
  await menuClick({ menuItemId: menu.id }, tab);
  await new Promise(setImmediate);
  assert.equal(badge, 'IMG');
  assert.equal(draws, 2);
  assert.equal(data.at(-1).imagePreviews, true);
  assert.deepEqual(Array.from(data.at(-1).messages[0].images), [thumbnail]);
  assert.match(data.at(-1).messages[0].text, /\/open/);
  await tick();
  assert.equal(data.length, 6);
  assert.equal(draws, 2);
  pictures = [];
  await tick();
  assert.equal(data.at(-1).cleared, true);
  sample = 'many images';
  pictures = Array.from({ length: 8 }, (_, i) => picture(thumbnail.replace('AAA', 'AA' + i)));
  await tick();
  assert.equal(data.at(-1).messages[0].images.length, 4);
  pictures = [picture(thumbnail), picture(thumbnail)];
  await tick();
  assert.equal(data.at(-1).messages[0].images.length, 1);
  pictures = [picture(thumbnail + 'x'.repeat(400000))];
  await tick();
  assert.equal(data.at(-1).messages[0].images, undefined);
  assert.match(data.at(-1).messages[0].text, /\/open/);
  const query = context.document.querySelectorAll;
  // All text and questions are retained when the 800 kB host budget leaves no room for pixels.
  sample = '界'.repeat(10000);
  pictures = [picture(thumbnail + 'x'.repeat(105000))];
  context.document.querySelectorAll = (selector) => selector.includes('data-message-author-role')
    ? Array(12).fill(query(selector)[0])
    : Array.from({ length: 8 }, (_, i) => ({
        ...card(true),
        querySelector: () => node(i + '界'.repeat(3999)),
        querySelectorAll: () => Array.from({ length: 12 }, (_, j) => node(j + '界'.repeat(998))),
      }));
  await tick();
  assert.equal(data.at(-1).messages.length, 12);
  assert.equal(data.at(-1).questions.length, 8);
  assert.ok(data.at(-1).messages.every((message) => !message.images));
  context.document.querySelectorAll = query;
  sample = 'text only';
  await click(tab);
  assert.equal(tick, null);
  await click(tab);
  await new Promise(setImmediate);
  assert.equal(badge, 'ON');
  assert.equal(data.at(-1).imagePreviews, undefined);
  assert.equal(data.at(-1).messages[0].text, sample);
  await click(tab);
  console.log(
    'Browser simulation passed for text default, opt-in images, fallback, limits, host ID, questions, deduplication, stop and project shortcuts.',
  );
}
run().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
