import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import { fileURLToPath } from 'node:url';
import mbgl from '@maplibre/maplibre-gl-native';
import sharp from 'sharp';
import { Compression, PMTiles } from 'pmtiles';

sharp.cache(false);

const __dirname = path.dirname(fileURLToPath(import.meta.url));
export const DIST_ROOT = path.resolve(__dirname, '..');

export function resolveFrom(baseDir, rawPath) {
  if (!rawPath) return null;
  return path.isAbsolute(rawPath) ? rawPath : path.resolve(baseDir, rawPath);
}

export function loadConfig(configPath) {
  const target = configPath ? path.resolve(configPath) : path.join(DIST_ROOT, 'config.json');
  if (!fs.existsSync(target)) {
    throw new Error(
      `Config file not found: ${target}. Copy config.example.json to config.json or pass --config <path>.`
    );
  }
  return {
    configPath: target,
    baseDir: path.dirname(target),
    config: JSON.parse(fs.readFileSync(target, 'utf-8')),
  };
}

export class LocalFileSource {
  constructor(filePath) {
    this.filePath = filePath;
    this.fh = null;
  }

  async open() {
    if (!this.fh) {
      this.fh = await fs.promises.open(this.filePath, 'r');
    }
  }

  getKey() {
    return this.filePath;
  }

  async getBytes(offset, length) {
    await this.open();
    const buf = Buffer.allocUnsafe(length);
    const { bytesRead } = await this.fh.read(buf, 0, length, offset);
    const slice = bytesRead === length ? buf : buf.subarray(0, bytesRead);
    return {
      data: slice.buffer.slice(slice.byteOffset, slice.byteOffset + slice.byteLength),
    };
  }

  async close() {
    if (this.fh) {
      await this.fh.close();
      this.fh = null;
    }
  }
}

export async function nodeDecompress(buf, compression) {
  if (compression === Compression.None || compression === Compression.Unknown) {
    return buf;
  }
  const input = Buffer.from(buf);
  let out;
  if (compression === Compression.Gzip) {
    out = zlib.gunzipSync(input);
  } else if (compression === Compression.Brotli) {
    out = zlib.brotliDecompressSync(input);
  } else if (compression === Compression.Zstd) {
    out = zlib.zstdDecompressSync(input);
  } else {
    throw new Error(`Unsupported compression: ${compression}`);
  }
  return out.buffer.slice(out.byteOffset, out.byteOffset + out.byteLength);
}

class LRUCache {
  constructor(limit = 64) {
    this.limit = limit;
    this.map = new Map();
  }

  get(key) {
    const val = this.map.get(key);
    if (val === undefined) return undefined;
    this.map.delete(key);
    this.map.set(key, val);
    return val;
  }

  set(key, val) {
    if (this.map.has(key)) this.map.delete(key);
    this.map.set(key, val);
    if (this.map.size > this.limit) {
      const oldest = this.map.keys().next().value;
      this.map.delete(oldest);
    }
  }
}

export function tileCenterLonLat(z, x, y) {
  const n = 2 ** z;
  const lon = ((x + 0.5) / n) * 360 - 180;
  const latRad = Math.atan(Math.sinh(Math.PI * (1 - (2 * (y + 0.5)) / n)));
  const lat = (latRad * 180) / Math.PI;
  return [lon, lat];
}

export async function createRenderer({
  pmtilesPath,
  stylePath,
  spritesDir,
  fontsDir,
  mode = 'tile',
  margin = 0,
  dither = 0,
  colours = 64,
  quality = 75,
  effort = 7,
  mvtCacheSize = 64,
  attributionText = '© OpenStreetMap contributors',
}) {
  if (!pmtilesPath || !fs.existsSync(pmtilesPath)) {
    throw new Error(`Input vector PMTiles not found: ${pmtilesPath}`);
  }
  if (!stylePath || !fs.existsSync(stylePath)) {
    throw new Error(`Style JSON not found: ${stylePath}`);
  }
  if (!spritesDir || !fontsDir) {
    throw new Error('spritesDir and fontsDir are required.');
  }

  const fileSource = new LocalFileSource(pmtilesPath);
  await fileSource.open();
  const archive = new PMTiles(fileSource, undefined, nodeDecompress);
  const mvtCache = new LRUCache(mvtCacheSize);
  const glyphCache = new Map();
  const missingGlyphs = new Set();

  const spriteCache = new Map();
  for (const fname of ['sprite.json', 'sprite.png']) {
    const fpath = path.join(spritesDir, fname);
    if (fs.existsSync(fpath)) {
      spriteCache.set(fname, fs.readFileSync(fpath));
    }
  }

  const styleObj = JSON.parse(fs.readFileSync(stylePath, 'utf-8'));

  const request = (req, callback) => {
    const url = req.url;

    if (url.startsWith('http://') || url.startsWith('https://')) {
      callback(new Error(`Refused remote HTTP URL in offline renderer: ${url}`));
      return;
    }

    if (url.startsWith('local://sprites/')) {
      const name = path.basename(url);
      const data = spriteCache.get(name);
      if (!data) {
        callback(new Error(`Missing sprite asset: ${name} in ${spritesDir}`));
        return;
      }
      callback(null, { data });
      return;
    }

    if (url.startsWith('local://fonts/')) {
      const rel = url.slice('local://fonts/'.length);
      const slash = rel.indexOf('/');
      if (slash < 0) {
        callback(null, { data: Buffer.alloc(0) });
        return;
      }
      const fontstack = decodeURIComponent(rel.slice(0, slash));
      const rangeFile = decodeURIComponent(rel.slice(slash + 1));
      const cacheKey = `${fontstack}/${rangeFile}`;
      if (glyphCache.has(cacheKey)) {
        callback(null, { data: glyphCache.get(cacheKey) });
        return;
      }
      const diskPath = path.join(fontsDir, fontstack, rangeFile);
      if (fs.existsSync(diskPath)) {
        const buf = fs.readFileSync(diskPath);
        glyphCache.set(cacheKey, buf);
        callback(null, { data: buf });
      } else {
        missingGlyphs.add(cacheKey);
        const empty = Buffer.alloc(0);
        glyphCache.set(cacheKey, empty);
        callback(null, { data: empty });
      }
      return;
    }

    if (url.startsWith('pmtiles://')) {
      const m = url.match(/^pmtiles:\/\/[^/]+\/(\d+)\/(\d+)\/(\d+)\.pbf/);
      if (!m) {
        callback(new Error(`Invalid tile URL: ${url}`));
        return;
      }
      const tz = Number(m[1]);
      const tx = Number(m[2]);
      const ty = Number(m[3]);
      const tkey = `${tz}/${tx}/${ty}`;
      const cached = mvtCache.get(tkey);
      if (cached !== undefined) {
        if (cached === null) {
          callback(null, {});
        } else {
          callback(null, { data: cached });
        }
        return;
      }

      archive
        .getZxy(tz, tx, ty)
        .then((res) => {
          if (!res || !res.data || res.data.byteLength === 0) {
            mvtCache.set(tkey, null);
            callback(null, {});
            return;
          }
          let buf = Buffer.from(res.data);
          if (buf.length >= 2 && buf[0] === 0x1f && buf[1] === 0x8b) {
            buf = zlib.gunzipSync(buf);
          }
          mvtCache.set(tkey, buf);
          callback(null, { data: buf });
        })
        .catch((err) => callback(err));
      return;
    }

    callback(new Error(`Unhandled offline asset URL: ${url}`));
  };

  const map = new mbgl.Map({ mode, ratio: 1, request });
  map.load(styleObj);

  let badgeOverlay = null;
  if (attributionText) {
    const escaped = attributionText
      .replaceAll('&', '&amp;')
      .replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;');
    const svgWidth = Math.min(252, Math.max(120, Math.ceil(attributionText.length * 5.2) + 14));
    const textX = svgWidth - 3;
    const svg = `<svg width="${svgWidth}" height="13" xmlns="http://www.w3.org/2000/svg"><text x="${textX}" y="10" text-anchor="end" font-family="Arial, Helvetica, sans-serif" font-size="9" font-weight="bold" stroke="#ffffff" stroke-width="2.2" stroke-linejoin="round" paint-order="stroke" fill="#333333">${escaped}</text></svg>`;
    const { data, info } = await sharp(Buffer.from(svg))
      .ensureAlpha()
      .raw()
      .toBuffer({ resolveWithObject: true });
    badgeOverlay = {
      input: data,
      raw: { width: info.width, height: info.height, channels: 4 },
      left: 256 - info.width,
      top: 256 - info.height,
    };
  }

  const renderSize = 256 + 2 * margin;
  const pngOpts = {
    palette: true,
    colours,
    quality,
    effort,
    dither,
    compressionLevel: 9,
  };

  async function renderTilePng(z, x, y) {
    if (z === 0) {
      const raw = await new Promise((resolve, reject) => {
        map.render(
          {
            zoom: 0,
            width: 512,
            height: 512,
            center: [0, 0],
            bearing: 0,
            pitch: 0,
          },
          (err, buf) => {
            if (err) reject(err);
            else resolve(buf);
          }
        );
      });
      const resized = await sharp(raw, { raw: { width: 512, height: 512, channels: 4 } })
        .resize(256, 256, { kernel: 'lanczos3' })
        .raw()
        .toBuffer();
      let img = sharp(resized, { raw: { width: 256, height: 256, channels: 4 } });
      if (badgeOverlay) img = img.composite([badgeOverlay]);
      return img.removeAlpha().png(pngOpts).toBuffer();
    }

    const center = tileCenterLonLat(z, x, y);
    const raw = await new Promise((resolve, reject) => {
      map.render(
        {
          zoom: z - 1,
          width: renderSize,
          height: renderSize,
          center,
          bearing: 0,
          pitch: 0,
        },
        (err, buf) => {
          if (err) reject(err);
          else resolve(buf);
        }
      );
    });

    let img;
    if (margin > 0) {
      const cropped = await sharp(raw, {
        raw: { width: renderSize, height: renderSize, channels: 4 },
      })
        .extract({ left: margin, top: margin, width: 256, height: 256 })
        .raw()
        .toBuffer();
      img = sharp(cropped, { raw: { width: 256, height: 256, channels: 4 } });
    } else {
      img = sharp(raw, { raw: { width: 256, height: 256, channels: 4 } });
    }
    if (badgeOverlay) {
      img = img.composite([badgeOverlay]);
    }
    return img.removeAlpha().png(pngOpts).toBuffer();
  }

  async function close() {
    map.release();
    await fileSource.close();
  }

  return { renderTilePng, close, missingGlyphs };
}

if (process.argv.includes('--worker')) {
  let config = {};
  const cfgIdx = process.argv.indexOf('--config');
  if (cfgIdx >= 0 && process.argv[cfgIdx + 1]) {
    config = JSON.parse(process.argv[cfgIdx + 1]);
  }
  const renderer = await createRenderer(config);

  process.on('message', async (msg) => {
    if (!msg) return;
    if (msg.type === 'shutdown') {
      await renderer.close();
      process.exit(0);
    }
    if (msg.type === 'batch') {
      const results = [];
      try {
        for (const [z, x, y] of msg.tiles) {
          const png = await renderer.renderTilePng(z, x, y);
          results.push([z, x, y, png.toString('base64')]);
        }
        process.send({ type: 'batch_done', batchId: msg.batchId, results });
      } catch (err) {
        process.send({
          type: 'batch_error',
          batchId: msg.batchId,
          error: err?.stack || String(err),
        });
      }
    }
  });

  process.send({ type: 'ready' });
}
