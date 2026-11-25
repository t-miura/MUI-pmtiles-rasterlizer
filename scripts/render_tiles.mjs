import fs from 'node:fs';
import path from 'node:path';
import { fork } from 'node:child_process';
import { DatabaseSync } from 'node:sqlite';
import { fileURLToPath } from 'node:url';
import { DIST_ROOT, loadConfig, resolveFrom } from './render_worker.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const DEFAULT_OSM_ATTR = '<a href="https://www.openstreetmap.org/copyright">&copy; OpenStreetMap contributors</a>';

function parseArgs(argv) {
  const args = {
    config: null,
    tiles: null,
    output: null,
    style: null,
    pmtiles: null,
    spritesDir: null,
    fontsDir: null,
    zooms: null,
    workers: null,
    mode: null,
    margin: null,
    dither: null,
    colours: null,
    quality: null,
    effort: null,
    mvtCacheSize: null,
    batchSize: null,
    recycleEvery: null,
    attributionText: null,
    attributionMeta: null,
    reset: false,
    stats: null,
  };
  for (let i = 0; i < argv.length; i++) {
    const k = argv[i];
    if (k === '--reset') {
      args.reset = true;
    } else if (k === '--config') {
      args.config = path.resolve(argv[++i]);
    } else if (k === '--tiles') {
      args.tiles = path.resolve(argv[++i]);
    } else if (k === '--output') {
      args.output = path.resolve(argv[++i]);
    } else if (k === '--style') {
      args.style = path.resolve(argv[++i]);
    } else if (k === '--pmtiles') {
      args.pmtiles = path.resolve(argv[++i]);
    } else if (k === '--sprites-dir') {
      args.spritesDir = path.resolve(argv[++i]);
    } else if (k === '--fonts-dir') {
      args.fontsDir = path.resolve(argv[++i]);
    } else if (k === '--zooms') {
      args.zooms = new Set(argv[++i].split(',').map((s) => Number(s.trim())));
    } else if (k === '--workers') {
      args.workers = Number(argv[++i]);
    } else if (k === '--mode') {
      args.mode = argv[++i];
    } else if (k === '--margin') {
      args.margin = Number(argv[++i]);
    } else if (k === '--dither') {
      args.dither = Number(argv[++i]);
    } else if (k === '--colours') {
      args.colours = Number(argv[++i]);
    } else if (k === '--quality') {
      args.quality = Number(argv[++i]);
    } else if (k === '--effort') {
      args.effort = Number(argv[++i]);
    } else if (k === '--mvt-cache') {
      args.mvtCacheSize = Number(argv[++i]);
    } else if (k === '--batch-size') {
      args.batchSize = Number(argv[++i]);
    } else if (k === '--recycle-every') {
      args.recycleEvery = Number(argv[++i]);
    } else if (k === '--attribution-text') {
      args.attributionText = argv[++i];
    } else if (k === '--attribution-meta') {
      args.attributionMeta = argv[++i];
    } else if (k === '--stats') {
      args.stats = path.resolve(argv[++i]);
    } else {
      throw new Error(`Unknown flag: ${k}`);
    }
  }
  return args;
}

function resolveOptions(args) {
  let cfg = {};
  let baseDir = DIST_ROOT;
  if (args.config || fs.existsSync(path.join(DIST_ROOT, 'config.json'))) {
    const loaded = loadConfig(args.config);
    cfg = loaded.config;
    baseDir = loaded.baseDir;
  }
  const inputCfg = cfg.input || {};
  const pathsCfg = cfg.paths || {};
  const renderCfg = cfg.render || {};
  const attrCfg = cfg.attribution || {};

  const pmtilesPath = args.pmtiles || resolveFrom(baseDir, inputCfg.vectorPmtiles || './data/region.pmtiles');
  const stylePath = args.style || resolveFrom(baseDir, pathsCfg.generatedStyle || './assets/style.mui.json');
  const spritesDir = args.spritesDir || resolveFrom(baseDir, pathsCfg.spritesDir || './assets/sprites');
  const fontsDir = args.fontsDir || resolveFrom(baseDir, pathsCfg.fontsDir || './assets/fonts');

  if (!args.tiles || !args.output) {
    throw new Error('--tiles <tile_list.json> and --output <out.mbtiles> are required.');
  }

  return {
    tiles: args.tiles,
    output: args.output,
    style: stylePath,
    pmtiles: pmtilesPath,
    spritesDir,
    fontsDir,
    zooms: args.zooms,
    workers: args.workers ?? renderCfg.workers ?? 4,
    mode: args.mode ?? renderCfg.mode ?? 'tile',
    margin: args.margin ?? renderCfg.margin ?? 0,
    dither: args.dither ?? renderCfg.dither ?? 0,
    colours: args.colours ?? renderCfg.colours ?? 64,
    quality: args.quality ?? renderCfg.quality ?? 75,
    effort: args.effort ?? renderCfg.effort ?? 7,
    mvtCacheSize: args.mvtCacheSize ?? renderCfg.mvtCacheSize ?? 64,
    batchSize: args.batchSize ?? renderCfg.batchSize ?? 64,
    recycleEvery: args.recycleEvery ?? renderCfg.recycleEvery ?? 25000,
    attributionText: args.attributionText ?? attrCfg.bakedText ?? '© OpenStreetMap contributors',
    attributionMeta: args.attributionMeta ?? attrCfg.metadataHtml ?? null,
    reset: args.reset,
    stats: args.stats,
  };
}

function initDb(dbPath, reset, metaInfo) {
  fs.mkdirSync(path.dirname(dbPath), { recursive: true });
  if (reset) {
    for (const suffix of ['', '-wal', '-shm']) {
      if (fs.existsSync(dbPath + suffix)) fs.unlinkSync(dbPath + suffix);
    }
  }
  const db = new DatabaseSync(dbPath);
  db.exec(`
    PRAGMA journal_mode = WAL;
    PRAGMA synchronous = NORMAL;
    CREATE TABLE IF NOT EXISTS metadata (name TEXT, value TEXT);
    CREATE UNIQUE INDEX IF NOT EXISTS metadata_idx ON metadata (name);
    CREATE TABLE IF NOT EXISTS tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB);
    CREATE UNIQUE INDEX IF NOT EXISTS tile_index ON tiles (zoom_level, tile_column, tile_row);
  `);

  const upsertMeta = db.prepare('INSERT OR REPLACE INTO metadata (name, value) VALUES (?, ?)');
  for (const [k, v] of Object.entries(metaInfo)) {
    upsertMeta.run(k, String(v));
  }
  return db;
}

function makeBatches(tiles, batchSize) {
  const groups = new Map();
  for (const [z, x, y] of tiles) {
    const shift = Math.max(0, z - 14);
    const key = `${x >> shift}/${y >> shift}`;
    let arr = groups.get(key);
    if (!arr) {
      arr = [];
      groups.set(key, arr);
    }
    arr.push([z, x, y]);
  }
  const batches = [];
  for (const group of groups.values()) {
    group.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2]);
    for (let i = 0; i < group.length; i += batchSize) {
      batches.push(group.slice(i, i + batchSize));
    }
  }
  return batches;
}

function computeBoundsAndCenter(tiles) {
  let minLon = 180;
  let maxLon = -180;
  let minLat = 85.05112878;
  let maxLat = -85.05112878;
  let minZoom = 99;
  for (const [z, x, y] of tiles) {
    if (z < minZoom) minZoom = z;
    const n = 2 ** z;
    const x0 = (x / n) * 360 - 180;
    const x1 = ((x + 1) / n) * 360 - 180;
    const y1 = (Math.atan(Math.sinh(Math.PI * (1 - (2 * y) / n))) * 180) / Math.PI;
    const y0 = (Math.atan(Math.sinh(Math.PI * (1 - (2 * (y + 1)) / n))) * 180) / Math.PI;
    if (x0 < minLon) minLon = x0;
    if (x1 > maxLon) maxLon = x1;
    if (y0 < minLat) minLat = y0;
    if (y1 > maxLat) maxLat = y1;
  }
  minLon = Math.max(-180, minLon);
  maxLon = Math.min(180, maxLon);
  minLat = Math.max(-85.05112878, minLat);
  maxLat = Math.min(85.05112878, maxLat);
  const cLon = (minLon + maxLon) / 2;
  const cLat = (minLat + maxLat) / 2;
  return {
    bounds: `${minLon.toFixed(6)},${minLat.toFixed(6)},${maxLon.toFixed(6)},${maxLat.toFixed(6)}`,
    center: `${cLon.toFixed(6)},${cLat.toFixed(6)},${minZoom}`,
  };
}

function formatDuration(sec) {
  if (!Number.isFinite(sec) || sec < 0) return '?';
  const s = Math.round(sec);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  if (h > 0) return `${h}h${m}m${r}s`;
  if (m > 0) return `${m}m${r}s`;
  return `${r}s`;
}

async function main() {
  const opts = resolveOptions(parseArgs(process.argv.slice(2)));
  const tileDoc = JSON.parse(fs.readFileSync(opts.tiles, 'utf-8'));
  let targetTiles = tileDoc.tiles;
  if (opts.zooms) {
    targetTiles = targetTiles.filter(([z]) => opts.zooms.has(z));
  }
  if (targetTiles.length === 0) {
    throw new Error(`No tiles to render in ${opts.tiles}`);
  }

  let minZoom = 99;
  let maxZoom = -1;
  for (const [z] of targetTiles) {
    if (z < minZoom) minZoom = z;
    if (z > maxZoom) maxZoom = z;
  }
  const { bounds, center } = computeBoundsAndCenter(targetTiles);

  let attributionMeta = opts.attributionMeta;
  if (!attributionMeta && fs.existsSync(opts.style)) {
    const st = JSON.parse(fs.readFileSync(opts.style, 'utf-8'));
    const firstSource = st?.sources ? Object.values(st.sources)[0] : null;
    attributionMeta = firstSource?.attribution || null;
  }
  if (!attributionMeta) {
    attributionMeta = DEFAULT_OSM_ATTR;
  }

  const db = initDb(opts.output, opts.reset, {
    name: `${tileDoc.name || 'map'}_mui`,
    type: 'baselayer',
    version: '1.0',
    format: 'png',
    minzoom: minZoom,
    maxzoom: maxZoom,
    bounds,
    center,
    attribution: attributionMeta,
  });

  const existing = new Set();
  for (const row of db.prepare('SELECT zoom_level, tile_column, tile_row FROM tiles').iterate()) {
    const z = row.zoom_level;
    const x = row.tile_column;
    const y = (1 << z) - 1 - row.tile_row;
    existing.add(`${z}/${x}/${y}`);
  }

  const pending = [];
  for (const [z, x, y] of targetTiles) {
    if (!existing.has(`${z}/${x}/${y}`)) {
      pending.push([z, x, y]);
    }
  }

  console.log(
    `[render] target=${targetTiles.length}, skipped=${targetTiles.length - pending.length}, pending=${pending.length}, workers=${opts.workers}, mode=${opts.mode}, margin=${opts.margin}`
  );

  const renderedByZoom = {};
  const bytesByZoom = {};
  const t0 = performance.now();

  if (pending.length > 0) {
    const batches = makeBatches(pending, opts.batchSize);
    const workerScript = path.join(__dirname, 'render_worker.mjs');
    const workerCfg = JSON.stringify({
      pmtilesPath: opts.pmtiles,
      stylePath: opts.style,
      spritesDir: opts.spritesDir,
      fontsDir: opts.fontsDir,
      mode: opts.mode,
      margin: opts.margin,
      dither: opts.dither,
      colours: opts.colours,
      quality: opts.quality,
      effort: opts.effort,
      mvtCacheSize: opts.mvtCacheSize,
      attributionText: opts.attributionText,
    });

    const insertStmt = db.prepare(
      'INSERT OR REPLACE INTO tiles (zoom_level, tile_column, tile_row, tile_data) VALUES (?, ?, ?, ?)'
    );

    let nextBatchIdx = 0;
    let doneTiles = 0;
    let lastReport = performance.now();
    const reportIntervalMs = pending.length > 10000 ? 15000 : 2500;
    const numWorkers = Math.min(opts.workers, batches.length);

    await new Promise((resolve, reject) => {
      let alive = 0;
      let failed = false;

      const spawnWorker = () => {
        alive++;
        const w = fork(workerScript, ['--worker', '--config', workerCfg], {
          execPath: process.execPath,
          stdio: ['ignore', 'inherit', 'inherit', 'ipc'],
        });
        const state = { tilesDone: 0, recycling: false };

        const dispatchNext = () => {
          if (failed || state.recycling) return;
          if (nextBatchIdx >= batches.length) {
            w.send({ type: 'shutdown' });
            return;
          }
          const batchId = nextBatchIdx++;
          w.send({ type: 'batch', batchId, tiles: batches[batchId] });
        };

        w.on('message', (msg) => {
          if (failed) return;
          if (msg.type === 'ready') {
            dispatchNext();
          } else if (msg.type === 'batch_done') {
            db.exec('BEGIN');
            try {
              for (const [z, x, y, b64] of msg.results) {
                const buf = Buffer.from(b64, 'base64');
                const tmsY = (1 << z) - 1 - y;
                insertStmt.run(z, x, tmsY, buf);
                renderedByZoom[z] = (renderedByZoom[z] || 0) + 1;
                bytesByZoom[z] = (bytesByZoom[z] || 0) + buf.length;
                doneTiles++;
                state.tilesDone++;
              }
              db.exec('COMMIT');
            } catch (e) {
              db.exec('ROLLBACK');
              failed = true;
              reject(e);
              return;
            }

            const now = performance.now();
            if (now - lastReport > reportIntervalMs || doneTiles === pending.length) {
              const dt = (now - t0) / 1000;
              const tps = doneTiles / dt;
              const etaSec = tps > 0 ? (pending.length - doneTiles) / tps : 0;
              console.log(
                `[progress] ${doneTiles}/${pending.length} (${((doneTiles / pending.length) * 100).toFixed(1)}%) - ${tps.toFixed(1)} tiles/s - ETA ${formatDuration(etaSec)}`
              );
              lastReport = now;
            }

            if (opts.recycleEvery > 0 && state.tilesDone >= opts.recycleEvery && nextBatchIdx < batches.length) {
              state.recycling = true;
              w.send({ type: 'shutdown' });
            } else {
              dispatchNext();
            }
          } else if (msg.type === 'batch_error') {
            failed = true;
            reject(new Error(`Worker batch ${msg.batchId} error: ${msg.error}`));
          }
        });

        w.on('error', (err) => {
          if (!failed) {
            failed = true;
            reject(err);
          }
        });

        w.on('exit', (code) => {
          if (!failed && code !== 0) {
            alive--;
            failed = true;
            reject(new Error(`Worker exited with code ${code}`));
            return;
          }
          if (!failed && state.recycling && nextBatchIdx < batches.length) {
            spawnWorker();
          }
          alive--;
          if (!failed && alive === 0) {
            resolve();
          }
        });
      };

      for (let i = 0; i < numWorkers; i++) {
        spawnWorker();
      }
    });
  }

  const elapsedSec = (performance.now() - t0) / 1000;
  const dbSummary = {};
  for (const row of db
    .prepare(
      'SELECT zoom_level, COUNT(*) AS cnt, SUM(LENGTH(tile_data)) AS total_bytes FROM tiles GROUP BY zoom_level ORDER BY zoom_level'
    )
    .iterate()) {
    dbSummary[row.zoom_level] = {
      count: row.cnt,
      totalBytes: row.total_bytes,
      avgKb: row.total_bytes / row.cnt / 1024,
    };
  }

  db.exec('PRAGMA wal_checkpoint(TRUNCATE); PRAGMA journal_mode = DELETE;');
  db.close();

  const report = {
    output: opts.output,
    workers: opts.workers,
    mode: opts.mode,
    margin: opts.margin,
    dither: opts.dither,
    colours: opts.colours,
    targetCount: targetTiles.length,
    renderedCount: pending.length,
    skippedCount: targetTiles.length - pending.length,
    elapsedSec,
    throughputTilesPerSec: pending.length > 0 ? pending.length / elapsedSec : 0,
    renderedByZoom,
    bytesByZoom,
    dbSummary,
  };

  console.log('[report]', JSON.stringify(report, null, 2));
  if (opts.stats) {
    fs.mkdirSync(path.dirname(opts.stats), { recursive: true });
    fs.writeFileSync(opts.stats, JSON.stringify(report, null, 2), 'utf-8');
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
