'use strict';

// npm exposes the actual JS entrypoint here, including on Windows. Calling
// it through Node avoids building a shell command from the working directory.
const { spawnSync } = require('node:child_process');
const { createRequire } = require('node:module');
const path = require('node:path');
const { flags, resolvePython } = require('../bin/runtime.cjs');

function verifyImages(worker) {
  // Resolve the encoders from the same installation as the tested decoder.
  // A developer checkout's node_modules must not make a broken tarball pass.
  const installed = createRequire(worker);
  const pixel = { width: 1, height: 1, data: Buffer.from([255, 0, 0, 255]) };
  const samples = [
    installed('pngjs').PNG.sync.write(pixel),
    installed('jpeg-js').encode(pixel, 95).data,
  ];
  for (const input of samples) {
    const result = spawnSync(process.execPath, [worker, '1', '1', '1', '0', '0'], {
      input, timeout: 10000, windowsHide: true, shell: false,
    });
    const rgb = result.stdout;
    if (result.status !== 0 || rgb.length !== 7 || rgb.readUInt32BE() !== 0x00010001 ||
        rgb[4] < 245 || rgb[5] > 10 || rgb[6] > 10) {
      throw new Error('The installed image worker could not decode the red test pixel.');
    }
  }
}

async function main() {
  if (process.argv[2] === '--verify-images') return verifyImages(process.argv[3]);
  const npm = process.env.npm_execpath;
  if (!npm || !path.isAbsolute(npm))
    throw new Error('Run with npm run verify:install or npm run package.');
  const python = await resolvePython();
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
