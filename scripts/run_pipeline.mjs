import fs from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { loadConfig, resolveFrom } from './render_worker.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const DEFAULT_OSM_ATTR = '<a href="https://www.openstreetmap.org/copyright">&copy; OpenStreetMap contributors</a>';

function parseArgs(argv) {
  const args = {
    config: null,
    only: null,
    mergeOnly: false,
    reset: false,
    workers: null,
    pmtilesBin: null,
    skipStyle: false,
    skipPrepare: false,
  };
  for (let i = 0; i < argv.length; i++) {
    const k = argv[i];
    if (k === '--config') {
      args.config = path.resolve(argv[++i]);
    } else if (k === '--only') {
      args.only = new Set(argv[++i].split(',').map((s) => s.trim()).filter(Boolean));
    } else if (k === '--merge-only') {
      args.mergeOnly = true;
    } else if (k === '--reset') {
      args.reset = true;
    } else if (k === '--workers') {
      args.workers = Number(argv[++i]);
    } else if (k === '--pmtiles-bin') {
      args.pmtilesBin = argv[++i];
    } else if (k === '--skip-style') {
      args.skipStyle = true;
    } else if (k === '--skip-prepare') {
      args.skipPrepare = true;
    } else {
      throw new Error(`Unknown flag: ${k}`);
    }
  }
  return args;
}

function runCmd(cmd, args, cwd, inherit = true) {
  const res = spawnSync(cmd, args, {
    cwd,
    stdio: inherit ? 'inherit' : 'pipe',
    encoding: 'utf-8',
  });
  if (res.error) {
    throw new Error(`Failed to execute '${cmd}': ${res.error.message}`);
  }
  if (res.status !== 0) {
    throw new Error(`Command failed (${res.status}): ${cmd} ${args.join(' ')}\n${res.stderr || ''}`);
  }
  return res;
}

function resolvePmtilesBin(rawBin, baseDir) {
  const bin = rawBin || 'pmtiles';
  if (bin.includes('/') || bin.includes('\\') || bin.startsWith('.')) {
    return resolveFrom(baseDir, bin);
  }
  return bin;
}

function resolvePythonBin() {
  for (const cand of ['python', 'python3']) {
    const res = spawnSync(cand, ['--version'], { encoding: 'utf-8' });
    if (!res.error && res.status === 0) return cand;
  }
  throw new Error('Could not find Python 3 executable (python or python3) in PATH.');
}

function verifyPmtiles(pmtilesBin, filePath, cwd) {
  if (!fs.existsSync(filePath)) return false;
  const res = spawnSync(pmtilesBin, ['verify', filePath], { cwd, encoding: 'utf-8' });
  return res.status === 0;
}

function showPmtilesInfo(pmtilesBin, filePath, cwd) {
  const res = runCmd(pmtilesBin, ['show', filePath], cwd, false);
  const text = (res.stdout || '') + (res.stderr || '');
  const pick = (re) => {
    const m = text.match(re);
    return m ? m[1] : null;
  };
  return {
    bytes: fs.statSync(filePath).size,
    addressedTiles: Number(pick(/addressed tiles count:\s*(\d+)/) || 0),
    tileEntries: Number(pick(/tile entries count:\s*(\d+)/) || 0),
    tileContents: Number(pick(/tile contents count:\s*(\d+)/) || 0),
    minZoom: Number(pick(/min zoom:\s*(\d+)/) || 0),
    maxZoom: Number(pick(/max zoom:\s*(\d+)/) || 0),
    tileType: pick(/tile type:\s*(\S+)/),
    tileCompression: pick(/tile compression:\s*(\S+)/),
    clustered: pick(/clustered:\s*(\S+)/),
    rawShow: text.trim(),
  };
}

function main() {
  const args = parseArgs(process.argv.slice(2));
  const { configPath, baseDir, config } = loadConfig(args.config);
  const pathsCfg = config.paths || {};
  const styleCfg = config.style || {};
  const renderCfg = config.render || {};
  const attrCfg = config.attribution || {};
  const budgetCfg = config.budget || {};

  const tmpDir = resolveFrom(baseDir, pathsCfg.tmpDir || './tmp');
  const tilesDir = path.join(tmpDir, 'tiles');
  const mbtilesDir = path.join(tmpDir, 'mbtiles');
  const statsDir = path.join(tmpDir, 'stats');
  const tmpPmtilesDir = path.join(tmpDir, 'pmtiles_tmp');
  const outputDir = resolveFrom(baseDir, pathsCfg.outputDir || './output');
  const tiersDir = path.join(outputDir, 'tiers');
  const finalOut = resolveFrom(baseDir, pathsCfg.finalPmtiles || './output/map.pmtiles');
  const stylePath = resolveFrom(baseDir, pathsCfg.generatedStyle || './assets/style.mui.json');
  const pmtilesBin = resolvePmtilesBin(args.pmtilesBin || pathsCfg.pmtilesBin, baseDir);

  const workers = args.workers ?? renderCfg.workers ?? 4;
  const maxGiB = Number(budgetCfg.maxMergedGiB ?? 27.5);
  const maxBytes = Math.floor(maxGiB * 1024 ** 3);

  // Confirm pmtiles CLI works before expensive rendering
  runCmd(pmtilesBin, ['version'], baseDir, false);

  fs.mkdirSync(tilesDir, { recursive: true });
  fs.mkdirSync(mbtilesDir, { recursive: true });
  fs.mkdirSync(statsDir, { recursive: true });
  fs.mkdirSync(tmpPmtilesDir, { recursive: true });
  fs.mkdirSync(tiersDir, { recursive: true });
  fs.mkdirSync(path.dirname(finalOut), { recursive: true });

  const tiers = config.tiers || [];
  if (tiers.length === 0) {
    throw new Error('config.tiers is empty.');
  }

  if (!args.mergeOnly) {
    const pyBin = resolvePythonBin();
    if (!args.skipStyle && !styleCfg.skipBuild) {
      console.log('=== [pipeline] building offline MapLibre style ===');
      runCmd(pyBin, [path.join(__dirname, 'build_style.py'), '--config', configPath], baseDir, true);
    }
    if (!args.skipPrepare && !args.only) {
      console.log('=== [pipeline] preparing disjoint tile lists ===');
      runCmd(pyBin, [path.join(__dirname, 'prepare_tiles.py'), '--config', configPath, '--strict-samples'], baseDir, true);
    }
  }

  const orderedByPriority = tiers
    .map((t, idx) => ({ ...t, _idx: idx, _priority: t.priority ?? idx + 1 }))
    .sort((a, b) => a._priority - b._priority || a._idx - b._idx);

  const tiersToRun = args.mergeOnly
    ? []
    : orderedByPriority.filter((t) => !args.only || args.only.has(t.name));

  for (const tier of tiersToRun) {
    const tname = tier.name;
    const pmPath = path.join(tiersDir, `${tname}.pmtiles`);
    const mbPath = path.join(mbtilesDir, `${tname}.mbtiles`);
    const tilesPath = path.join(tilesDir, `${tname}.json`);
    const statsPath = path.join(statsDir, `${tname}.json`);

    if (!fs.existsSync(tilesPath)) {
      throw new Error(`Tile list not found for tier '${tname}': ${tilesPath}. Run prepare_tiles.py first.`);
    }

    if (!args.reset && verifyPmtiles(pmtilesBin, pmPath, baseDir)) {
      console.log(`[pipeline] skip verified tier: ${tname}`);
      continue;
    }

    console.log(`\n=== [pipeline] rendering tier: ${tname} (priority=${tier._priority}) ===`);
    const renderArgs = [
      path.join(__dirname, 'render_tiles.mjs'),
      '--config',
      configPath,
      '--workers',
      String(workers),
      '--tiles',
      tilesPath,
      '--output',
      mbPath,
      '--stats',
      statsPath,
    ];
    if (args.reset) renderArgs.push('--reset');
    runCmd(process.execPath, renderArgs, baseDir, true);

    console.log(`=== [pipeline] converting tier: ${tname} ===`);
    runCmd(pmtilesBin, ['convert', '--force', '--tmpdir', tmpPmtilesDir, mbPath, pmPath], baseDir, true);

    console.log(`=== [pipeline] verifying tier: ${tname} ===`);
    runCmd(pmtilesBin, ['verify', pmPath], baseDir, true);
  }

  const summary = { projectName: config.projectName || 'mui_map', tiers: {} };
  for (const tier of tiers) {
    const tname = tier.name;
    const pmPath = path.join(tiersDir, `${tname}.pmtiles`);
    if (fs.existsSync(pmPath)) {
      const info = showPmtilesInfo(pmtilesBin, pmPath, baseDir);
      const statsPath = path.join(statsDir, `${tname}.json`);
      const renderStats = fs.existsSync(statsPath) ? JSON.parse(fs.readFileSync(statsPath, 'utf-8')) : null;
      summary.tiers[tname] = {
        priority: tier.priority ?? null,
        optional: Boolean(tier.optional),
        ...info,
        renderStats,
      };
    }
  }

  fs.writeFileSync(path.join(statsDir, 'summary.json'), JSON.stringify(summary, null, 2), 'utf-8');

  if (args.only && !args.mergeOnly) {
    console.log('\n[pipeline] --only run complete. Tier summary saved.');
    return;
  }

  const requiredTiers = tiers.filter((t) => !t.optional);
  const missingReq = requiredTiers.filter((t) => !summary.tiers[t.name]).map((t) => t.name);
  if (missingReq.length > 0) {
    throw new Error(`Cannot merge: required tier(s) missing: ${missingReq.join(', ')}`);
  }

  const requiredBytes = requiredTiers.reduce((acc, t) => acc + summary.tiers[t.name].bytes, 0);
  if (requiredBytes > maxBytes) {
    console.error(
      `[budget-exceeded] Required tiers total ${(requiredBytes / 1024 ** 3).toFixed(2)} GiB > maxMergedGiB=${maxGiB.toFixed(2)} GiB!`
    );
    for (const t of tiers) {
      if (summary.tiers[t.name]) {
        console.error(`  ${t.name} (optional=${Boolean(t.optional)}): ${(summary.tiers[t.name].bytes / 1024 ** 3).toFixed(3)} GiB`);
      }
    }
    process.exit(2);
  }

  let runningBytes = requiredBytes;
  const selectedNames = new Set(requiredTiers.map((t) => t.name));
  const omittedOptional = [];
  const optionalByPriority = orderedByPriority.filter((t) => t.optional && summary.tiers[t.name]);

  for (const t of optionalByPriority) {
    const b = summary.tiers[t.name].bytes;
    if (runningBytes + b <= maxBytes) {
      selectedNames.add(t.name);
      runningBytes += b;
    } else {
      omittedOptional.push(t.name);
    }
  }

  if (omittedOptional.length > 0) {
    console.log(`[pipeline] Omitted optional tier(s) to stay within ${maxGiB.toFixed(2)} GiB budget: ${omittedOptional.join(', ')}`);
  }

  // Merge in config.tiers[] order so overview low-zoom tier comes first
  const mergeList = tiers.map((t) => t.name).filter((name) => selectedNames.has(name));
  if (fs.existsSync(finalOut)) fs.unlinkSync(finalOut);

  if (mergeList.length === 1) {
    const singleSrc = path.join(tiersDir, `${mergeList[0]}.pmtiles`);
    console.log(`=== [pipeline] copying single verified tier -> ${finalOut} ===`);
    fs.copyFileSync(singleSrc, finalOut);
  } else {
    const mergeInputs = mergeList.map((t) => path.join(tiersDir, `${t}.pmtiles`));
    console.log(`=== [pipeline] merging ${mergeList.length} tiers -> ${finalOut} ===`);
    runCmd(pmtilesBin, ['merge', ...mergeInputs, finalOut], baseDir, true);
  }

  // Normalize merged JSON metadata so minzoom/maxzoom/name/attribution reflect all included tiers
  const preInfo = showPmtilesInfo(pmtilesBin, finalOut, baseDir);
  let attributionMeta = (attrCfg.metadataHtml || '').trim();
  if (!attributionMeta && fs.existsSync(stylePath)) {
    const st = JSON.parse(fs.readFileSync(stylePath, 'utf-8'));
    const firstSource = st?.sources ? Object.values(st.sources)[0] : null;
    attributionMeta = (firstSource?.attribution || '').trim();
  }
  if (!attributionMeta) {
    attributionMeta = DEFAULT_OSM_ATTR;
  }

  const metaJsonPath = path.join(tmpDir, 'merged_metadata.json');
  const mergedMeta = {
    name: `${config.projectName || 'mui_map'}`,
    type: 'baselayer',
    version: '1.0',
    format: 'png',
    minzoom: String(preInfo.minZoom),
    maxzoom: String(preInfo.maxZoom),
    attribution: attributionMeta,
  };
  fs.writeFileSync(metaJsonPath, JSON.stringify(mergedMeta, null, 2), 'utf-8');
  console.log('=== [pipeline] normalizing merged archive JSON metadata ===');
  runCmd(pmtilesBin, ['edit', '--metadata', metaJsonPath, finalOut], baseDir, true);

  console.log('=== [pipeline] verifying final PMTiles archive ===');
  runCmd(pmtilesBin, ['verify', finalOut], baseDir, true);
  const finalInfo = showPmtilesInfo(pmtilesBin, finalOut, baseDir);

  summary.merged = {
    path: finalOut,
    maxMergedGiB: maxGiB,
    omittedOptional,
    tiersIncluded: mergeList,
    ...finalInfo,
  };
  fs.writeFileSync(path.join(statsDir, 'summary.json'), JSON.stringify(summary, null, 2), 'utf-8');

  console.log('\n[pipeline] FINAL MERGED SUMMARY:');
  console.log(finalInfo.rawShow);
  console.log(`Final size: ${(finalInfo.bytes / 1024 ** 3).toFixed(3)} GiB (${(finalInfo.bytes / 1e9).toFixed(3)} GB)`);
}

main();
