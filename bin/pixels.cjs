'use strict';

// Private worker. Receive a bounded PNG/JPEG stream and return two big-endian
// 16-bit dimensions followed by RGB pixels. Never open paths from agent output.
const fs = require('node:fs');

function decode(bytes) {
  if (!bytes.length || bytes.length > 16 * 1024 * 1024) throw new Error('Invalid image size');
  if (bytes[0] === 0x89 && bytes.toString('ascii', 1, 4) === 'PNG') {
    const width = bytes.readUInt32BE(16);
    const height = bytes.readUInt32BE(20);
    if (!width || !height || width * height > 20e6) throw new Error('Invalid PNG dimensions');
    return require('pngjs').PNG.sync.read(bytes);
  }
  if (bytes[0] === 0xff && bytes[1] === 0xd8) {
    return require('jpeg-js').decode(bytes, {
      maxResolutionInMP: 20,
      maxMemoryUsageInMB: 192,
      useTArray: true,
    });
  }
  throw new Error('Open original for this format');
}

function scale(image, maxWidth, maxHeight, zoom, panX, panY) {
  const { data, width, height } = image;
  const ratio = Math.min(maxWidth / width, maxHeight / height) * zoom;
  const scaledW = Math.max(1, Math.round(width * ratio));
  const scaledH = Math.max(1, Math.round(height * ratio));
  const w = Math.min(maxWidth, scaledW);
  const h = Math.min(maxHeight, scaledH);
  const offsetX = Math.round((scaledW - w) * panX);
  const offsetY = Math.round((scaledH - h) * panY);
  const out = Buffer.alloc(4 + w * h * 3);
  out.writeUInt16BE(w);
  out.writeUInt16BE(h, 2);
  let pos = 4;

  // Average the entire source area when shrinking, so fine lines and text
  // remain visible. Transparent pixels blend against a neutral background.
  for (let y = 0; y < h; y++) {
    const y0 = Math.floor((y + offsetY) * height / scaledH);
    const y1 = Math.max(y0 + 1, Math.floor((y + offsetY + 1) * height / scaledH));
    for (let x = 0; x < w; x++) {
      const x0 = Math.floor((x + offsetX) * width / scaledW);
      const x1 = Math.max(x0 + 1, Math.floor((x + offsetX + 1) * width / scaledW));
      let red = 0, green = 0, blue = 0;
      for (let row = y0; row < y1; row++) {
        for (let col = x0; col < x1; col++) {
          const p = 4 * (row * width + col);
          const alpha = data[p + 3] / 255;
          const background = (1 - alpha) * 28;
          red += data[p] * alpha + background;
          green += data[p + 1] * alpha + background;
          blue += data[p + 2] * alpha + background;
        }
      }
      const count = (y1 - y0) * (x1 - x0);
      out[pos++] = Math.round(red / count);
      out[pos++] = Math.round(green / count);
      out[pos++] = Math.round(blue / count);
    }
  }
  return out;
}

try {
  const [w, h, zoom, x, y] = process.argv.slice(2).map(Number);
  if (
    !Number.isInteger(w) || !Number.isInteger(h) || w < 1 || h < 1 || w > 1200 || h > 900 ||
    !(zoom >= 1 && zoom <= 8 && x >= 0 && x <= 1 && y >= 0 && y <= 1)
  ) throw new Error('Invalid target dimensions');
  const pixels = scale(decode(fs.readFileSync(0)), w, h, zoom, x, y);
  process.stdout.write(pixels);
} catch {
  process.exitCode = 1;
}
