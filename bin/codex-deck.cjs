#!/usr/bin/env node
'use strict';

const path = require('node:path');
const { spawn } = require('node:child_process');
const { resolvePython, flags, bundledCodex, missingCodex } = require('./runtime.cjs');
const { version } = require('../package.json');

async function main(args) {
  if (args.length === 1 && args[0] === '--version') {
    console.log('Codex Deck ' + version);
    return;
  }
  const runtime = bundledCodex();
  if (args[0] === 'login' || (args.length === 1 && args[0] === '--codex-version')) {
    if (args[0] === 'login' && (args.length > 2 ||
        (args.length === 2 && !['--help', '--device-auth', 'status'].includes(args[1])))) {
      throw new Error('Usage: codex-deck login [status | --device-auth | --help]');
    }
    if (!runtime) throw new Error(missingCodex);
    // Native Codex owns the login flow. No shell, key arguments, or copied credentials.
    return run(runtime, args[0] === 'login' ? args : ['--version'], process.env);
  }
  const help = args.includes('--help') || args.includes('-h');
  const python = await resolvePython({ allowDownload: !help });
  if (!python) {
    console.log(
      'Codex Deck ' +
        version +
        '\nUsage: codex-deck [project] [options]\n' +
        '  --setup    Prepare Python and test the bundled interface\n' +
        '  login      Sign in through the included Codex CLI\n' +
        '  --codex-version  Print the included Codex version\n' +
        '  --check    Check your existing Codex sign-in and model catalog\n' +
        '  --check-update  Look for a newer Codex Deck version\n' +
        '  --version  Print the installed version\n' +
        'Run codex-deck --setup, then codex-deck --help for all options.',
    );
    return;
  }
  const script = path.resolve(__dirname, '..', 'launch.py');
  return run(python, [...flags, script, ...args], {
    ...process.env,
    CODEX_DECK_NODE: process.execPath,
    CODEX_DECK_BUNDLED_CODEX: runtime || '',
  });
}

async function run(executable, args, env) {
  const child = spawn(executable, args, {
    stdio: 'inherit',
    shell: false,
    env,
  });
  // The terminal already sends Ctrl+C to its foreground process group.
  // Let the TUI unwind and restore the terminal before exiting Node.
  const interrupt = () => {};
  const terminate = () => child.kill('SIGTERM');
  process.on('SIGINT', interrupt);
  process.on('SIGTERM', terminate);
  try {
    process.exitCode = await new Promise((resolve, reject) => {
      child.once('error', reject);
      child.once('exit', (code, signal) => resolve(code ?? (signal === 'SIGINT' ? 130 : 1)));
    });
  } finally {
    process.off('SIGINT', interrupt);
    process.off('SIGTERM', terminate);
  }
}

main(process.argv.slice(2)).catch((error) => {
  console.error('Codex Deck: ' + error.message);
  process.exitCode = 1;
});
