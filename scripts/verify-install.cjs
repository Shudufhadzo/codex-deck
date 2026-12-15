'use strict';

// npm exposes the actual JS entrypoint here, including on Windows. Calling
// it through Node avoids building a shell command from the working directory.
const { spawnSync } = require('node:child_process');
const path = require('node:path');
const { flags, resolvePython } = require('../bin/runtime.cjs');

async function main() {
  const npm = process.env.npm_execpath;
  if (!npm || !path.isAbsolute(npm))
    throw new Error('Run with npm run verify:install or npm run package.');
  const python = await resolvePython({ allowDownload: false });
  if (!python) throw new Error('Building the package requires CPython 3.11+.');
  const child = spawnSync(
    python,
    [...flags, path.join(__dirname, 'package.py'), process.execPath, npm, ...process.argv.slice(2)],
    { stdio: 'inherit', shell: false },
  );
  if (child.error) throw child.error;
  process.exitCode = child.status ?? 1;
}
main().catch((error) => {
  console.error(error.message);
  process.exitCode = 1;
});
