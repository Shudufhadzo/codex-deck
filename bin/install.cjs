'use strict';

// No authentication, browser setup or global Python changes during npm install.
const { bundledCodex, missingCodex, resolvePython } = require('./runtime.cjs');

async function prepare() {
  if (!bundledCodex()) throw new Error(missingCodex);
  await resolvePython();
}

prepare().catch((error) => {
  console.error('Codex Deck setup: ' + error.message);
  process.exitCode = 1;
});
