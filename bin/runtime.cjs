'use strict';

// npm prepares the runtime at install time. If install scripts were disabled,
// the launcher performs exactly the same setup on first use.
const { spawnSync } = require('node:child_process');
const { createHash } = require('node:crypto');
const { createRequire } = require('node:module');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const pins = require('./runtimes.json');
const flags = ['-I', '-S', '-B', '-X', 'utf8'];
const probe = [
  'import sys, json, ssl, asyncio, ctypes, zlib',
  'assert sys.implementation.name == "cpython" and (3, 11) <= sys.version_info < (4, 0)',
  'print(json.dumps(sys.executable))',
].join('; ');

// Resolve npm's platform alias from @openai/codex's own package. This handles
// nested and hoisted installs as well as npx without invoking any shell shim.
function bundledCodex(platform = process.platform, arch = process.arch, resolve = require.resolve) {
  const cpu = { x64: 'x86_64', arm64: 'aarch64' }[arch];
  const os = { darwin: 'apple-darwin', win32: 'pc-windows-msvc', linux: 'unknown-linux-musl' }[platform];
  if (!cpu || !os) return null;
  const target = '@openai/codex-' + platform + '-' + arch;
  let manifest;
  try {
    manifest = resolve('@openai/codex/package.json');
  } catch {
    return null;
  }
  const roots = [path.dirname(manifest)];
  try {
    roots.unshift(path.dirname(createRequire(manifest).resolve(target + '/package.json')));
  } catch {
    // Older CLI packages shipped their own vendor directory.
  }
  for (const root of roots) {
    for (const folder of ['bin', 'codex']) {
      const file = path.join(
        root, 'vendor', cpu + '-' + os, folder, platform === 'win32' ? 'codex.exe' : 'codex',
      );
      if (fs.statSync(file, { throwIfNoEntry: false })?.isFile()) return file;
    }
  }
  return null;
}

const missingCodex =
  'The npm installation is missing its Codex runtime. ' +
  'Run npm install -g --include=optional codex-deck-cli to repair it.';

function executable(python, args = []) {
  if (!path.isAbsolute(python) || !fs.existsSync(python)) return null;
  const run = spawnSync(python, [...args, ...flags, '-c', probe], {
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'ignore'],
    timeout: 8000,
    windowsHide: true,
    shell: false,
  });
  if (run.status !== 0) return null;
  try {
    const actual = JSON.parse(run.stdout);
    return typeof actual === 'string' && path.isAbsolute(actual) && fs.existsSync(actual)
      ? actual
      : null;
  } catch {
    return null;
  }
}

function candidates(platform, search, cwd) {
  const win = platform === 'win32';
  const paths = win ? path.win32 : path.posix;
  const names = win
    ? ['python.exe', 'python3.exe', 'py.exe']
    : ['python3', 'python3.14', 'python3.13', 'python3.12', 'python3.11', 'python'];
  const result = [];
  const seen = new Set();
  for (const entry of search.split(paths.delimiter)) {
    const dir = entry.replace(/^"(.*)"$/, '$1');
    if (!paths.isAbsolute(dir) || paths.relative(cwd, dir) === '') continue;
    // npm injects project and ancestor .bin folders into lifecycle scripts.
    // Never probe a project's executable as a system interpreter.
    if (/[\\/]node_modules[\\/]\.bin[\\/]?$/i.test(dir)) continue;
    // App execution aliases open the Store. /usr/bin/python3 can prompt for Xcode.
    if (win && /[\\/]WindowsApps[\\/]?$/i.test(dir)) continue;
    for (const name of names) {
      const file = paths.join(dir, name);
      if ((platform === 'darwin' && file === '/usr/bin/python3') || seen.has(file)) continue;
      seen.add(file);
      result.push([file, name === 'py.exe' ? ['-3'] : []]);
    }
  }
  return result;
}

function runtimeSpec(platform, arch, base) {
  const key = platform + '-' + arch;
  const asset = pins.assets[key];
  if (!asset)
    throw new Error('Unsupported platform ' + key + '. Use Windows or macOS on x64 or ARM64.');
  const paths = platform === 'win32' ? path.win32 : path.posix;
  const folder = paths.join(
    base,
    'CodexDeck',
    'runtime',
    pins.version + '-' + pins.release + '-' + key,
  );
  const binary = platform === 'win32' ? 'python/python.exe' : 'python/bin/python3.11';
  return { ...asset, folder, binary, python: paths.join(folder, binary) };
}

function runtimeHome() {
  if (process.platform === 'win32') {
    const local = process.env.LOCALAPPDATA;
    return local && path.isAbsolute(local) ? local : path.join(os.homedir(), 'AppData', 'Local');
  }
  return path.join(os.homedir(), 'Library', 'Application Support');
}

function checkBytes(asset, bytes) {
  if (
    bytes.length !== asset.size ||
    createHash('sha256').update(bytes).digest('hex') !== asset.sha256
  ) {
    throw new Error(
      'Python runtime did not pass the size and SHA-256 checks. Nothing was extracted.',
    );
  }
}

async function download(asset) {
  const hosts = new Set([
    'github.com',
    'release-assets.githubusercontent.com',
    'objects.githubusercontent.com',
  ]);
  const signal = AbortSignal.timeout(180000);
  let url = new URL(asset.url);
  for (let attempt = 0; attempt < 5; attempt++) {
    if (url.protocol !== 'https:' || !hosts.has(url.host) || url.username || url.password) {
      throw new Error('Unexpected Python download destination.');
    }
    const response = await fetch(url, { signal, redirect: 'manual' });
    if (response.status >= 300 && response.status < 400 && response.headers.has('location')) {
      await response.body?.cancel();
      url = new URL(response.headers.get('location'), url);
      continue;
    }
    if (!response.ok || !response.body)
      throw new Error('Python download returned HTTP ' + response.status);
    const chunks = [];
    let total = 0;
    for await (const chunk of response.body) {
      total += chunk.length;
      if (total > asset.size) throw new Error('Python download exceeded the pinned archive size.');
      chunks.push(chunk);
    }
    return Buffer.concat(chunks, total);
  }
  throw new Error('Too many redirects while downloading Python.');
}

function cached(asset) {
  if (!fs.existsSync(asset.folder)) return null;
  const receipt = path.join(asset.folder, '.verified');
  if (fs.existsSync(receipt) && fs.readFileSync(receipt, 'utf8').trim() === asset.sha256) {
    const candidate = executable(asset.python);
    if (candidate) return candidate;
  }
  throw new Error(
    'The cached Python runtime could not start. Move this directory aside and retry: ' +
      asset.folder,
  );
}

async function install(asset, fetchArchive = download) {
  const bytes = await fetchArchive(asset);
  checkBytes(asset, bytes);
  const root = path.dirname(asset.folder);
  if (!path.isAbsolute(root)) throw new Error('Expected an absolute runtime directory.');
  fs.mkdirSync(root, { recursive: true, mode: 0o700 });
  const stage = fs.mkdtempSync(path.join(root, '.setup-'));
  try {
    const archive = path.join(stage, 'runtime.tar.gz');
    fs.writeFileSync(archive, bytes, { flag: 'wx', mode: 0o600 });
    const tar =
      process.platform === 'win32'
        ? path.join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'tar.exe')
        : '/usr/bin/tar';
    const env = { ...process.env };
    delete env.TAR_OPTIONS;
    const proc = spawnSync(tar, ['-xzf', archive, '-C', stage], {
      timeout: 120000,
      windowsHide: true,
      env,
      shell: false,
      stdio: 'ignore',
    });
    if (proc.status !== 0) throw new Error('Cannot extract Python using ' + tar + '.');
    fs.unlinkSync(archive);
    if (!executable(path.join(stage, asset.binary)))
      throw new Error('The downloaded Python runtime could not start.');
    fs.writeFileSync(path.join(stage, '.verified'), asset.sha256 + '\n', {
      flag: 'wx',
      mode: 0o600,
    });
    // Publish a complete tree atomically. A simultaneous first launch may win.
    try {
      fs.renameSync(stage, asset.folder);
    } catch (error) {
      if (!fs.existsSync(asset.folder)) throw error;
    }
    return cached(asset);
  } finally {
    if (
      path.dirname(stage) === root &&
      path.basename(stage).startsWith('.setup-') &&
      fs.existsSync(stage)
    ) {
      fs.rmSync(stage, { recursive: true, force: true, maxRetries: 3 });
    }
  }
}

async function resolvePython({ allowDownload = true } = {}) {
  const override = process.env.CODEX_DECK_PYTHON;
  if (override && override !== 'managed') {
    const python = executable(override);
    if (!python)
      throw new Error(
        'CODEX_DECK_PYTHON must be an absolute path to a working CPython 3.11+ executable.',
      );
    return python;
  }
  if (!override) {
    for (const [file, args] of candidates(
      process.platform,
      process.env.PATH || '',
      process.cwd(),
    )) {
      const python = executable(file, args);
      if (python) return python;
    }
  }
  const asset = runtimeSpec(process.platform, process.arch, runtimeHome());
  const existing = cached(asset);
  if (existing) return existing;
  if (!allowDownload) return null;
  if (process.env.CODEX_DECK_NO_DOWNLOAD === '1') {
    throw new Error(
      'Runtime downloads are disabled. Unset CODEX_DECK_NO_DOWNLOAD then run codex-deck --setup.',
    );
  }
  console.error(
    'Codex Deck is downloading verified Python ' +
      pins.version +
      ' from Astral on GitHub (' +
      Math.ceil(asset.size / 1048576) +
      ' MiB, once per user).',
  );
  try {
    return await install(asset);
  } catch (error) {
    throw new Error(
      error.message + ' Check access to GitHub and retry npm install -g codex-deck-cli.',
    );
  }
}

module.exports = {
  flags,
  bundledCodex,
  missingCodex,
  executable,
  candidates,
  runtimeSpec,
  checkBytes,
  download,
  install,
  resolvePython,
};
