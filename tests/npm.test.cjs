'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const { createHash } = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const runtime = require('../bin/runtime.cjs');
const pkg = require('../package.json');
const pins = require('../bin/runtimes.json');
const launcher = path.resolve(__dirname, '..', pkg.bin['codex-deck']);

test('npm contains the portable command and no automatic install hooks', () => {
  assert.equal(pkg.name, 'codex-deck-cli');
  assert.equal(pkg.license, 'MIT');
  assert.ok(pkg.files.includes('LICENSE'));
  assert.equal(Object.keys(pkg.bin).length, 1);
  assert.match(fs.readFileSync(launcher, 'utf8'), /^#!\/usr\/bin\/env node\n/);
  assert.match(
    fs.readFileSync(path.resolve(__dirname, '../deck/__init__.py'), 'utf8'),
    new RegExp('__version__ = "' + pkg.version.replaceAll('.', '\\.') + '"'),
  );
  assert.deepEqual(pkg.os, ['darwin', 'win32']);
  assert.deepEqual(pkg.cpu, ['arm64', 'x64']);
  assert.equal(pkg.dependencies, undefined);
  for (const name of ['preinstall', 'install', 'postinstall', 'prepare'])
    assert.equal(pkg.scripts[name], undefined);
});

test('pinned runtime asset and executable paths cover Intel, x64 and ARM64', () => {
  const digests = new Set();
  for (const platform of ['darwin', 'win32']) {
    for (const arch of ['arm64', 'x64']) {
      const win = platform === 'win32';
      const asset = runtime.runtimeSpec(
        platform,
        arch,
        win ? 'C:\\Profile With Spaces' : '/Users/Sample User',
      );
      const target =
        (arch === 'arm64' ? 'aarch64' : 'x86_64') + (win ? '-pc-windows-msvc' : '-apple-darwin');
      assert.equal(
        asset.url,
        'https://github.com/astral-sh/python-build-standalone/releases/download/' +
          pins.release +
          '/cpython-' +
          pins.version +
          '%2B' +
          pins.release +
          '-' +
          target +
          '-install_only_stripped.tar.gz',
      );
      assert.ok(asset.size > 20000000 && asset.size < 30000000);
      assert.match(asset.sha256, /^[a-f0-9]{64}$/);
      digests.add(asset.sha256);
      assert.ok(asset.python.endsWith(win ? '\\python\\python.exe' : '/python/bin/python3.11'));
      assert.ok(asset.folder.includes(platform + '-' + arch));
    }
  }
  assert.equal(digests.size, 4);
  assert.throws(() => runtime.runtimeSpec('win32', 'ia32', 'C:\\Sample'), /Unsupported platform/);
});

test('search only uses absolute interpreter paths and skips CWD and OS installation stubs', () => {
  const windows = runtime.candidates(
    'win32',
    '.;relative;C:\\Work;C:\\test\\WindowsApps;"C:\\Real Python";C:\\Real Python',
    'C:\\work',
  );
  assert.deepEqual(windows, [
    ['C:\\Real Python\\python.exe', []],
    ['C:\\Real Python\\python3.exe', []],
    ['C:\\Real Python\\py.exe', ['-3']],
  ]);
  const mac = runtime.candidates(
    'darwin',
    '.:bin::/usr/bin:/opt/homebrew/bin:/work:/usr/local/bin',
    '/work',
  );
  assert.ok(
    !mac.some(([p]) => p === '/usr/bin/python3' || p.startsWith('/work') || !p.startsWith('/')),
  );
  assert.ok(mac.some(([p]) => p === '/opt/homebrew/bin/python3'));
  assert.ok(mac.some(([p]) => p === '/usr/local/bin/python3.11'));
});

test('a bad hash, incorrect size or untrusted URL is rejected before extraction', async () => {
  const original = Buffer.from('archive');
  const asset = {
    size: original.length,
    sha256: createHash('sha256').update(original).digest('hex'),
  };
  runtime.checkBytes(asset, original);
  await assert.rejects(
    runtime.install(asset, async () => Buffer.from('changed')),
    /SHA-256/,
  );
  await assert.rejects(
    runtime.install(asset, async () => Buffer.from('short')),
    /SHA-256/,
  );
  await assert.rejects(runtime.download({ url: 'http://github.com/file' }), /destination/);
  await assert.rejects(runtime.download({ url: 'https://example.invalid/file' }), /destination/);
});

test('version is available without Python, and invalid overrides never fall back silently', () => {
  const env = { ...process.env, CODEX_DECK_PYTHON: 'relative/path', CODEX_DECK_NO_DOWNLOAD: '1' };
  const version = spawnSync(process.execPath, [launcher, '--version'], { env, encoding: 'utf8' });
  assert.equal(version.status, 0);
  assert.equal(version.stdout.trim(), 'Codex Deck ' + pkg.version);
  const result = spawnSync(process.execPath, [launcher, '--setup'], { env, encoding: 'utf8' });
  assert.equal(result.status, 1);
  assert.match(result.stderr, /absolute path/);
});

test(
  'an offline computer can read help without creating a runtime',
  { skip: !pkg.os.includes(process.platform) },
  () => {
    const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'deck-offline-'));
    try {
      const env = {
        ...process.env,
        HOME: directory,
        USERPROFILE: directory,
        LOCALAPPDATA: directory,
        CODEX_DECK_NO_DOWNLOAD: '1',
        CODEX_DECK_PYTHON: 'managed',
      };
      const help = spawnSync(process.execPath, [launcher, '--help'], { env, encoding: 'utf8' });
      assert.equal(help.status, 0);
      assert.match(help.stdout, /--setup/);
      const result = spawnSync(process.execPath, [launcher, '--setup'], { env, encoding: 'utf8' });
      assert.equal(result.status, 1);
      assert.match(result.stderr, /downloads are disabled/);
      assert.deepEqual(fs.readdirSync(directory), []);
    } finally {
      fs.rmdirSync(directory);
    }
  },
);
