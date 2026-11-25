# AGENTS.md — Agent & Harness Guide (`meshtastic-mui-pmtiles-builder`)

Operational specification for AI coding agents and CLI harnesses adapting this pipeline to build offline raster PMTiles v3 archives for **Meshtastic `device-ui` (MUI) >= v2.8.1** on `320×240` RGB565 devices (e.g., LilyGo T-Deck Plus).

---

## 1. Pipeline DAG & Architecture

```text
  config.json
       │
       ├──► scripts/fetch_assets.py    ──► assets/sprites/, assets/fonts/  (optional cache; zero-HTTP if offline cached)
       ├──► scripts/build_style.py     ──► assets/style.mui.json           (OpenMapTiles -> 320x240 RGB565 + -1 zoom shift)
       └──► scripts/prepare_tiles.py   ──► tmp/tiles/<tier>.json + manifest.json (strictly disjoint AOI enumeration)
                                                    │
                                                    ▼
                              scripts/run_pipeline.mjs (priority order + budget guard)
                                  ├─► scripts/render_tiles.mjs ◄─► scripts/render_worker.mjs (N forked procs, zero-HTTP)
                                  │       └─► tmp/mbtiles/<tier>.mbtiles (node:sqlite WAL, resumable)
                                  ├─► pmtiles convert ──► output/tiers/<tier>.pmtiles ──► pmtiles verify
                                  ├─► pmtiles merge   ──► output/map.pmtiles (within budget.maxMergedGiB)
                                  └─► pmtiles edit --metadata + pmtiles verify
                                                    │
                                                    ▼
                              scripts/extract_samples.mjs ──► output/samples/*.png (IHDR + 2x2 seam validation)
```

---

## 2. Config Schema Reference (`config.json`)

Copy [`config.example.json`](config.example.json) (global) or [`config.japan-example.json`](config.japan-example.json) (Japan MLIT N03 example) to `config.json`. All relative paths resolve against the directory holding the active `--config` file.

| Section | Key | Description |
| --- | --- | --- |
| `input` | `vectorPmtiles`, `baseStyleJson`, `sourceName`, `vectorMaxZoom` | Local OpenMapTiles vector `.pmtiles` & style JSON; default `sourceName="openmaptiles"`, `vectorMaxZoom=14`. |
| `paths` | `assetsDir`, `spritesDir`, `fontsDir`, `generatedStyle`, `polygonsDir`, `tmpDir`, `outputDir`, `finalPmtiles`, `pmtilesBin` | Directory layout + `pmtiles` CLI path or `"pmtiles"` from `PATH`. |
| `assets` | `spriteBaseUrl`, `fontBaseUrl`, `fontstacks[]`, `scripts[]`, `concurrency`, `delayMs` | Empty base URLs mean offline-only check (`fetch_assets.py` verifies local cache exists and exits `0`). Supported `scripts`: `latin`, `cyrillic`, `greek`, `cjk`, `all`. |
| `attribution` | `bakedText`, `metadataHtml` | Bottom-right PNG tile watermark + PMTiles metadata HTML. Keep OSM credit on OSM-derived builds. |
| `style` | `skipBuild`, `name`, `buildings` (`"none"\|"z17"`), `fontRegular`, `fontBold`, `stripNameJa`, `roadsMinorMinZoom` | Set `skipBuild: true` only when providing a pre-authored offline style JSON for non-OpenMapTiles schemas (e.g., Protomaps). |
| `render` | `workers`, `mode`, `margin`, `batchSize`, `recycleEvery`, `dither`, `colours`, `quality`, `effort`, `mvtCacheSize` | `mode="tile"` (`margin=0`), `dither=0`, `colours=64`, `recycleEvery=25000` give optimal speed/RAM/palette fidelity. |
| `budget` | `maxMergedGiB` | Safe microSD cap (e.g., `27.5` for 32 GiB card). Required tiers must fit; `optional: true` tiers trim cleanly if needed. |
| `tiers[]` | `{ name, priority, optional, sources[] }` | List order = `pmtiles merge` order (disjointness subtracts earlier tiers from later ones). Render executes in ascending `priority`. |
| `samples[]` | `{ name, lon, lat, zoom }` | Landmarks verified for coverage by `prepare_tiles.py` and extracted/validated by `extract_samples.mjs`. |

### Tier `sources[]` Schemas

Each source object requires zoom coverage via either `"zooms": [16, 17]` OR `"minZoom": 0, "maxZoom": 11` (and optional integer `"margin"`, default `0`), plus one of:
1. **`bbox`**: `{ "type": "bbox", "bbox": [minLon, minLat, maxLon, maxLat] }` — verify longitude-first order (`minLon < maxLon`, `minLat < maxLat`).
2. **`geojson`**: `{ "type": "geojson", "path": "./data/area.geojson", "filter": { "property": "...", "values": [...] } }` (or `"anyPropertyValues": [...]`). Supports `FeatureCollection`, `Feature`, `Polygon`, `MultiPolygon`.
3. **`jp_n03`**: `{ "type": "jp_n03", "prefectures": "all" | [13, 14], "municipalityCodes": ["13101"], "municipalityNames": ["..."] }`. Downloads/caches MLIT N03 simplified GeoJSONs (`01`–`47`) under `<polygonsDir>/jp_n03/`.

---

## 3. Agent Workflow When Adapting to a User's Region

1. **Preflight checks:**
   - Confirm `node -v` is `v20.x`, `v22.x`, or `v24.x` (Node 24 LTS required if using built-in `node:sqlite`; Node 26+ breaks `@maplibre/maplibre-gl-native@6.4.1` Windows prebuilds).
   - Confirm `python --version` (or `python3`) >= 3.10 and `pmtiles version` succeeds (`pmtilesBin`).
   - Run `npm install` if `node_modules/` is missing.
2. **Verify offline inputs & schema compatibility:**
   - Ensure `input.vectorPmtiles` exists locally and matches `input.sourceName` / `style.skipBuild`.
   - Ensure `spritesDir` contains `sprite.json` + `sprite.png` and `fontsDir/<fontstack>` contains `.pbf` glyphs (`python ./scripts/fetch_assets.py --config ./config.json --check-only`).
3. **Translate user AOIs into tiered `config.json` & dry-run:**
   - Put low-zoom broad context (`z0–z11`) at index 0 (`priority: 1`, `optional: false`).
   - Put key `z16–z18` hotspots in early `priority` values; mark broad mid-zoom fills (e.g., `z12–z15`) `"optional": true` with larger `priority` so budget trimming degrades gracefully without losing critical high-zoom areas.
   - Populate `samples[]` with exact landmarks requested by the user.
   - Run `python ./scripts/prepare_tiles.py --config ./config.json --dry-run --strict-samples`. Verify tile counts and estimated GiB match user expectations (`~2.5–5.0 KB/tile`) BEFORE rendering.
4. **Sample render & visual/compliance gate first:**
   - Run `python ./scripts/build_style.py --config ./config.json` and `python ./scripts/prepare_tiles.py --config ./config.json --strict-samples`.
   - Render the smallest / hotspot tier via `node ./scripts/run_pipeline.mjs --config ./config.json --only <hotspot_tier>`.
   - Extract sample PNGs and `2×2` seam grid via `node ./scripts/extract_samples.mjs --config ./config.json --pmtiles ./output/tiers/<hotspot_tier>.pmtiles --stitch-2x2 "seam:LON,LAT,17"`.
   - Verify PNG IHDR (`256×256`, `bitDepth=8`, `colorType=3`) and inspect image visually for label legibility, flat buildings, and bottom-right `© OpenStreetMap contributors` watermark.
5. **Full build & final verification:**
   - Run `node ./scripts/run_pipeline.mjs --config ./config.json --workers <N>` (omit `--reset` to resume interrupted builds).
   - Verify exit code `0` from `pmtiles verify <finalPmtiles>` and confirm both `pmtiles show` and `pmtiles show --metadata` show expected zoom bounds and `attribution`.

---

## 4. Non-Negotiable Technical Invariants & Pitfalls

- **MapLibre 512 px vs 256 px zoom shift:** [`render_worker.mjs`](scripts/render_worker.mjs) renders slippy zoom `z` at MapLibre `zoom: z - 1`. [`build_style.py`](scripts/build_style.py) shifts all style zoom bounds/stops by `-1`. Never apply `-1` twice. At `z === 0`, `render_worker.mjs` renders `512×512 @ zoom 0` and downscales to `256×256` before compositing attribution.
- **No concurrent `map.render()` on one `mbgl.Map`:** Keep tile rendering sequential inside each worker process; scale only via `--workers` (`child_process.fork`), keeping `sharp.cache(false)` and `--recycle-every 25000`.
- **Flat buildings at z17:** OpenMapTiles styles often cap `building` with `"maxzoom": 14`. When `--buildings z17` is active, `maxzoom` must be removed before setting `minzoom: 17`.
- **SQLite WAL checkpoint before `pmtiles convert`:** [`render_tiles.mjs`](scripts/render_tiles.mjs) executes `PRAGMA wal_checkpoint(TRUNCATE); PRAGMA journal_mode = DELETE;` on close so `pmtiles convert` reads a consistent single-file MBTiles DB.
- **Silent missing glyph blocks:** Return `Buffer.alloc(0)` cleanly when a Unicode block `.pbf` (e.g., variation selectors) is absent; do not spam `stderr`.
- **Disjoint merge + metadata normalization:** [`prepare_tiles.py`](scripts/prepare_tiles.py) enforces `len(seen_union) == total_sum` globally across tiers. [`run_pipeline.mjs`](scripts/run_pipeline.mjs) runs `pmtiles edit --metadata` after `pmtiles merge` because `pmtiles merge` otherwise inherits the first input's lower `maxzoom` in JSON metadata.
- **Windows PNG overwrite quirk:** Unlink existing sample `.png` files before overwriting to avoid Windows file-lock errors.

---

## 5. Data-Source Compliance Guardrails

- **Never allow HTTP requests during rendering:** [`render_worker.mjs`](scripts/render_worker.mjs) explicitly throws on `http://` / `https://`. Do not remove this check.
- **Never strip OSM attribution on OSM-derived maps:** Retain both tile-baked `© OpenStreetMap contributors` (`attribution.bakedText`) and PMTiles metadata (`attribution.metadataHtml`) to satisfy ODbL 1.0 Produced Work requirements on HTML-less embedded UIs like Meshtastic MUI.
- **Never trigger bulk scraping of volunteer servers:** Keep `fetch_assets.py` concurrency capped (`<= 4`) and never point bulk builds at community servers such as `tile.openstreetmap.jp`. Prefer local Geofabrik + Tilemaker/Planetiler vector generation and local OFL-1.1 SDF glyph generation.
- **Preserve MLIT N03 attribution:** Whenever configuring `jp_n03`, inform users of the required source credit (`MLIT National Land Numerical Information N03` / `国土交通省「国土数値情報（行政区域データ）」`; redistribution via `smartnews-smri/japan-topography` MIT).
