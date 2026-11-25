import fs from 'node:fs';
import path from 'node:path';
import { PMTiles } from 'pmtiles';
import sharp from 'sharp';
import { DIST_ROOT, LocalFileSource, loadConfig, nodeDecompress, resolveFrom } from './render_worker.mjs';

function parseArgs(argv) {
  const args = {
    config: null,
    pmtiles: null,
    outDir: null,
    coords: null,
    stitch2x2: null,
  };
  for (let i = 0; i < argv.length; i++) {
    const k = argv[i];
    if (k === '--config') {
      args.config = path.resolve(argv[++i]);
    } else if (k === '--pmtiles') {
      args.pmtiles = path.resolve(argv[++i]);
    } else if (k === '--out-dir') {
      args.outDir = path.resolve(argv[++i]);
    } else if (k === '--coords') {
      args.coords = argv[++i];
    } else if (k === '--stitch-2x2') {
      args.stitch2x2 = argv[++i];
    } else {
      throw new Error(`Unknown flag: ${k}`);
    }
  }
  return args;
}

function lonlatToTile(lon, lat, z) {
  const n = 2 ** z;
  const x = Math.min(n - 1, Math.max(0, Math.floor(((lon + 180) / 360) * n)));
  const clampedLat = Math.max(-85.05112878, Math.min(85.05112878, lat));
  const latRad = (clampedLat * Math.PI) / 180;
  const y = Math.min(
    n - 1,
    Math.max(0, Math.floor(((1 - Math.log(Math.tan(latRad) + 1 / Math.cos(latRad)) / Math.PI) / 2) * n))
  );
  return { z, x, y };
}

function parseCoordItem(spec) {
  const colon = spec.indexOf(':');
  if (colon < 0) throw new Error(`Expected 'name:lon,lat,z', got '${spec}'`);
  const name = spec.slice(0, colon).trim();
  const parts = spec.slice(colon + 1).split(',').map((s) => Number(s.trim()));
  if (parts.length !== 3 || parts.some((v) => !Number.isFinite(v))) {
    throw new Error(`Expected numeric lon,lat,z in '${spec}'`);
  }
  return { name, lon: parts[0], lat: parts[1], zoom: parts[2] };
}

function readPngIhdr(buf) {
  const sig = buf.subarray(0, 8).toString('hex');
  if (sig !== '89504e470d0a1a0a') throw new Error(`Invalid PNG signature: ${sig}`);
  return {
    width: buf.readUInt32BE(16),
    height: buf.readUInt32BE(20),
    bitDepth: buf[24],
    colorType: buf[25],
  };
}

function safeWriteFile(outPath, buf) {
  fs.mkdirSync(path.dirname(outPath), { recursive: true });
  if (fs.existsSync(outPath)) fs.unlinkSync(outPath);
  fs.writeFileSync(outPath, buf);
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  let cfg = {};
  let baseDir = DIST_ROOT;
  if (args.config || fs.existsSync(path.join(DIST_ROOT, 'config.json'))) {
    const loaded = loadConfig(args.config);
    cfg = loaded.config;
    baseDir = loaded.baseDir;
  }

  const pathsCfg = cfg.paths || {};
  const pmtilesPath = args.pmtiles || resolveFrom(baseDir, pathsCfg.finalPmtiles || './output/map.pmtiles');
  const outDir = args.outDir || path.join(resolveFrom(baseDir, pathsCfg.outputDir || './output'), 'samples');

  if (!fs.existsSync(pmtilesPath)) {
    throw new Error(`PMTiles archive not found: ${pmtilesPath}`);
  }

  let sampleList = [];
  if (args.coords) {
    sampleList = args.coords.split(';').map((s) => s.trim()).filter(Boolean).map(parseCoordItem);
  } else if (Array.isArray(cfg.samples) && cfg.samples.length > 0) {
    sampleList = cfg.samples;
  }

  if (sampleList.length === 0 && !args.stitch2x2) {
    throw new Error('No samples configured. Pass --coords "name:lon,lat,z" or set config.samples[].');
  }

  const src = new LocalFileSource(pmtilesPath);
  await src.open();
  const archive = new PMTiles(src, undefined, nodeDecompress);

  try {
    for (const smp of sampleList) {
      const { z, x, y } = lonlatToTile(Number(smp.lon), Number(smp.lat), Number(smp.zoom));
      const res = await archive.getZxy(z, x, y);
      if (!res || !res.data || res.data.byteLength === 0) {
        throw new Error(`Missing tile in archive for sample '${smp.name}': ${z}/${x}/${y}`);
      }
      const buf = Buffer.from(res.data);
      const ihdr = readPngIhdr(buf);
      if (ihdr.width !== 256 || ihdr.height !== 256 || ihdr.bitDepth !== 8 || ihdr.colorType !== 3) {
        throw new Error(`Unexpected PNG IHDR for ${smp.name} (${z}/${x}/${y}): ${JSON.stringify(ihdr)}`);
      }
      const outPath = path.join(outDir, `${smp.name}.png`);
      safeWriteFile(outPath, buf);
      console.log(
        `[sample] ${smp.name}: ${z}/${x}/${y} -> ${outPath} (${buf.length} bytes, ${ihdr.width}x${ihdr.height} depth=${ihdr.bitDepth} colorType=${ihdr.colorType})`
      );
    }

    if (args.stitch2x2) {
      const item = parseCoordItem(args.stitch2x2);
      const { z, x, y } = lonlatToTile(item.lon, item.lat, item.zoom);
      const maxIdx = (1 << z) - 1;
      const coords = [
        [x, y, 0, 0],
        [Math.min(maxIdx, x + 1), y, 256, 0],
        [x, Math.min(maxIdx, y + 1), 0, 256],
        [Math.min(maxIdx, x + 1), Math.min(maxIdx, y + 1), 256, 256],
      ];
      const composites = [];
      for (const [tx, ty, left, top] of coords) {
        const res = await archive.getZxy(z, tx, ty);
        if (!res || !res.data) {
          throw new Error(`Missing 2x2 tile at ${z}/${tx}/${ty}`);
        }
        const buf = Buffer.from(res.data);
        const ihdr = readPngIhdr(buf);
        if (ihdr.width !== 256 || ihdr.height !== 256) {
          throw new Error(`Unexpected tile size at ${z}/${tx}/${ty}: ${JSON.stringify(ihdr)}`);
        }
        composites.push({ input: buf, left, top });
      }
      const gridPath = path.join(outDir, `${item.name}_2x2.png`);
      if (fs.existsSync(gridPath)) fs.unlinkSync(gridPath);
      fs.mkdirSync(path.dirname(gridPath), { recursive: true });
      await sharp({
        create: { width: 512, height: 512, channels: 3, background: { r: 244, g: 241, b: 234 } },
      })
        .composite(composites)
        .png()
        .toFile(gridPath);
      console.log(`[stitch] ${item.name}_2x2.png -> ${gridPath} (512x512 from z${z} origin ${x}/${y})`);
    }
  } finally {
    await src.close();
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
