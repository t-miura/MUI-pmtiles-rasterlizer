# Meshtastic MUI Offline PMTiles Builder

Generate offline, high-contrast **raster PNG PMTiles v3** map archives tailored for **Meshtastic `device-ui` (MUI) >= v2.8.1** on small embedded displays such as the **LilyGo T-Deck / T-Deck Plus** (`320×240` RGB565 TFT, `256×256 @1x` 8-bit indexed PNG tiles).

This package converts your local OpenMapTiles vector PMTiles archive into a multi-tier, storage-budgeted raster `.pmtiles` file **with zero live HTTP tile/style requests during rendering**, baked data attribution on every tile, and safe pause/resume support for multi-million tile builds.

- Japanese guide / 日本語ガイド: [`README.ja.md`](README.ja.md)
- AI / LLM Agent runbook: [`AGENTS.md`](AGENTS.md)

---

## Target Hardware & Archive Specification

| Requirement | Value |
| --- | --- |
| Firmware | Meshtastic `device-ui` (MUI) **>= v2.8.1** (PR #384 PMTiles reader) |
| Archive Format | **PMTiles v3**, `clustered: true`, `tile_type: png`, `tile_compression: none` |
| Tile Specification | `256×256` px `@1x`, **8-bit indexed PNG** (`bitDepth=8`, `colorType=3`, 64 colors default, no dithering) |
| microSD Card Formatting | **MBR partition table + exFAT** (FAT32 fails on archives > 4 GiB) |
| microSD Install Path | `/maps/<style>/<style>.pmtiles` (for example `/maps/osm/osm.pmtiles`) |

---

## Prerequisites

1. **Node.js `v20.x`, `v22.x`, or `v24.x` (Node 24 LTS recommended)**
   - **Why not Node 26+?** Prebuilt Windows native binaries for `@maplibre/maplibre-gl-native@6.4.1` currently stop at Node 24 (`ABI 137`; Node 26 `ABI 147` causes prebuild download errors).
   - **Why Node 24 LTS?** Node 24 includes built-in `node:sqlite` (`DatabaseSync`), eliminating native SQLite build tools (`node-gyp`) completely.
   - *Windows tip (no admin required):* Extract the official Node 24 Windows `.zip` into `./tools/node24/` and invoke `.\tools\node24\node.exe` / npm from that directory.
   - *Linux headless tip:* MapLibre Native requires an EGL/GL context (`libgl1`, `libegl1`, `libglfw3`, `libuv1`). On servers without a display, wrap commands with `xvfb-run -a`.
2. **Python 3.10+** — uses standard library only (no `pip install` needed).
3. **`go-pmtiles` CLI (`pmtiles`)** — download from [protomaps/go-pmtiles releases](https://github.com/protomaps/go-pmtiles/releases), place on `PATH`, or set `paths.pmtilesBin` in `config.json`.
4. **Install Node dependencies** inside this directory:
   ```bash
   npm install
   ```

---

## Step 1 — Prepare Compliant Vector Data, Sprites & Fonts

### A. Vector `.pmtiles` (OpenMapTiles schema)

The default [`scripts/build_style.py`](scripts/build_style.py) expects **OpenMapTiles** vector layers (`road_minor`, `building`, `poi_transit`, `place_city`, etc.) and an **OSM Bright**–compatible base `style.json`:

- **Recommended (fully local, zero server load):** Download a regional OpenStreetMap extract (`.osm.pbf`) from [Geofabrik](https://download.geofabrik.de/) and generate vector `.pmtiles` locally with **[Tilemaker](https://github.com/systemed/tilemaker)** (OpenMapTiles profile) or **[Planetiler](https://github.com/onthemap/planetiler)**.
- **Alternative schema (e.g., Protomaps Basemaps):** Set `"style": { "skipBuild": true }` in `config.json` and point `paths.generatedStyle` to your own offline-rewritten MapLibre style JSON using `local://sprites/sprite`, `local://fonts/{fontstack}/{range}.pbf`, and `pmtiles://<sourceName>/{z}/{x}/{y}.pbf`.

### B. Sprites and SDF Font Glyphs (`.pbf`)

The renderer runs **100% offline** (`http://` and `https://` URLs are rejected at render time). Populate:
- `./assets/sprites/sprite.json` and `./assets/sprites/sprite.png`
- `./assets/fonts/<Fontstack Name>/<start>-<end>.pbf` (matching `style.fontRegular` and `style.fontBold`, default `Noto Sans Regular` and `Noto Sans Bold`)

How to obtain them compliantly:
1. **Recommended (self-built from upstream open assets):**
   - Sprites: take `osm-bright` sprites from [openmaptiles/osm-bright-gl-style](https://github.com/openmaptiles/osm-bright-gl-style) (`BSD-3-Clause`).
   - SDF Glyph `.pbf` blocks: convert open-source **Noto Sans / Noto Sans JP / Noto Sans CJK** TTF/OTF fonts (`SIL OFL-1.1`) locally with [`build_pbf_glyphs`](https://github.com/mapbox/node-fontnik) or `tilemaker`/`font-maker`.
2. **Optional one-time mirror via `scripts/fetch_assets.py`:**
   - If you run your own local font server or have explicit permission to cache from a public endpoint, configure `assets.spriteBaseUrl`, `assets.fontBaseUrl`, and `assets.scripts` (`["latin"]`, `["latin", "cjk"]`, `["all"]`, etc.).
   - `fetch_assets.py` caches files permanently on disk and clamps concurrency (`1–4`) with request delays so repeat builds never re-fetch.
   - **Fair-use rule:** Do **not** scrape volunteer/donation-funded tile servers (such as OSMF Japan's `tile.openstreetmap.jp`) repeatedly or with high concurrency.

---

## Step 2 — Configure Your Area of Interest (AOI) & High-Zoom Tiers

Copy [`config.example.json`](config.example.json) (or [`config.japan-example.json`](config.japan-example.json) for Japan examples) to `config.json`:

```bash
cp config.example.json config.json
```

Raster tile count grows $4\times$ per zoom level, so high zooms (`z16–z18`) should be restricted to the specific cities, trails, or emergency corridors you care about. You define geographic scope in `tiers[]` using any mix of three AOI source types:

### Method 1: Bounding Box (`bbox`)

Best for rectangular regions, whole-country low-zoom overviews (`z0–z11`), or quick city hotspots.

```json
{
  "type": "bbox",
  "bbox": [-122.52, 37.70, -122.35, 37.82],
  "minZoom": 16,
  "maxZoom": 18,
  "margin": 0
}
```

- **Coordinate order is `[minLon, minLat, maxLon, maxLat]`** (WGS84 longitude first, latitude second — double check not to swap lat/lon!).
- Tools like [bboxfinder.com](https://bboxfinder.com/) or [geojson.io](https://geojson.io/) make reading `[minLon, minLat, maxLon, maxLat]` effortless.

### Method 2: Arbitrary Polygon (`geojson`)

Best for irregular borders, coastlines, hiking parks, transit corridors, or municipalities anywhere in the world — avoids rendering thousands of empty ocean/mountain tiles inside a bounding box.

1. Draw your region at [geojson.io](https://geojson.io/) (Save -> GeoJSON) or export boundary polygons from OpenStreetMap / Natural Earth / national census datasets.
2. Save the file locally (for example `./data/my_focus_area.geojson`) and reference it in `tiers[].sources[]`:

```json
{
  "type": "geojson",
  "path": "./data/my_focus_area.geojson",
  "filter": {
    "property": "name",
    "values": ["My Target District"]
  },
  "zooms": [17, 18],
  "margin": 1
}
```

- `filter` is optional; omit it to include every `Polygon`/`MultiPolygon` in the file, or use `"anyPropertyValues": [...]` to match a value against any property field.
- `margin: 1` expands each selected tile by a 1-tile ring (`3×3`) — useful at zoom boundaries (`z7–z13`) for smooth coastline/border transitions.

### Method 3: Japan Administrative Polygons (`jp_n03`)

Optional helper for Japan builds using simplified prefecture/municipality GeoJSONs from **MLIT National Land Numerical Information (`国土数値情報 行政区域データ N03`)** via `smartnews-smri/japan-topography` (`MIT`).

```json
{
  "type": "jp_n03",
  "prefectures": [13, 14],
  "municipalityCodes": ["13101", "13104"],
  "zooms": [18],
  "margin": 0
}
```

- `"prefectures"`: `"all"` (all 47 prefectures `01`–`47`) or an array of JIS prefecture integers (`1` = Hokkaido, `13` = Tokyo, `27` = Osaka, `47` = Okinawa, etc.).
- `"municipalityCodes"` / `"municipalityNames"`: optional filters using standard 5-digit `N03_007` codes or Japanese municipality names (`N03_003` / `N03_004` / `N03_005`). Omit both to include entire prefectures.

### Automatic Overlap Removal & Storage Budget Guard

- **Disjoint tiers:** `pmtiles merge` requires strictly non-overlapping `(z, x, y)` sets across archives. `prepare_tiles.py` processes `tiers[]` in list order and automatically subtracts any `(z, x, y)` already assigned to an earlier tier.
- **Estimating size:** With 64-color palette PNG (`dither: 0`), typical tiles average **~2–6 KB** depending on urban density (`~2.5–3.5 KB` sparse rural/coastal, `~5–8 KB` dense city centers). That puts **1 million tiles** at roughly **~2.5–4.5 GiB** after PMTiles deduplication.
- **Budget guard (`budget.maxMergedGiB`):** Tiers with `"optional": false` must always fit within `maxMergedGiB` (default `27.5 GiB` for a 32 GiB card). Tiers with `"optional": true` are rendered lowest-priority-last and automatically omitted from the final merged archive if including them would exceed `maxMergedGiB` (their individual `.pmtiles` remain saved in `output/tiers/`).

---

## Step 3 — Run, Inspect Samples & Deploy

Always start with a `--dry-run` tile count check and a small sample tier before committing hours to a large build.

```bash
# 1. Verify cached offline sprites/fonts (or fetch if configured)
python ./scripts/fetch_assets.py --config ./config.json

# 2. Preview tile counts and check sample coordinate coverage without writing files
python ./scripts/prepare_tiles.py --config ./config.json --dry-run --strict-samples

# 3. Build offline style JSON + write tile lists
python ./scripts/build_style.py --config ./config.json
python ./scripts/prepare_tiles.py --config ./config.json --strict-samples

# 4. Smoke-test ONE small/high-zoom tier first (e.g. your hotspot tier)
node ./scripts/run_pipeline.mjs --config ./config.json --only 04_hotspot_z18 --workers 4
node ./scripts/extract_samples.mjs --config ./config.json --pmtiles ./output/tiers/04_hotspot_z18.pmtiles --stitch-2x2 "check:LON,LAT,18"

# 5. Visually inspect ./output/samples/*.png (readability, building contrast, bottom-right OSM attribution).
#    When satisfied, run the full build (skips already-verified tier .pmtiles; safe to Ctrl-C and resume!):
node ./scripts/run_pipeline.mjs --config ./config.json --workers 6

# 6. Extract samples from final merged archive and inspect metadata
node ./scripts/extract_samples.mjs --config ./config.json
pmtiles verify ./output/map.pmtiles
pmtiles show ./output/map.pmtiles
```

### Resuming & Re-building

- **Resume after interruption:** Re-run the exact same `run_pipeline.mjs` command (without `--reset`). Unfinished tiers resume from existing rows in SQLite MBTiles; completed tiers verified by `pmtiles verify` are skipped.
- **Re-render one edited tier cleanly:** Adjust your tier config, rerun `prepare_tiles.py`, run `run_pipeline.mjs --only <tier_name> --reset`, then merge with `run_pipeline.mjs --merge-only`.

### Deploying to Meshtastic T-Deck / MUI

1. Format your microSD card as **MBR + exFAT**.
2. Create `/maps/osm/` (or `/maps/<style_name>/`) on the card and copy `./output/map.pmtiles` to `/maps/osm/osm.pmtiles`.
3. Insert the microSD into your T-Deck Plus running **Meshtastic `device-ui` (MUI) >= v2.8.1** and open the map screen.

---

## Troubleshooting

- **`building` layer invisible above z14:** OpenMapTiles styles often set `"maxzoom": 14` on flat `building` polygons while showing `building-3d` later. `build_style.py --buildings z17` removes `maxzoom` automatically when enabling flat z17 footprints.
- **Node `prebuild-install` 404 on `npm install`:** Confirm `node -v` outputs `v20.x`, `v22.x`, or `v24.x`.
- **Blank tiles at `z0`:** Do not render slippy `z0` at MapLibre `zoom: -1`. [`render_worker.mjs`](scripts/render_worker.mjs) special-cases `z === 0` by rendering `512×512` at `zoom: 0` and downscaling to `256×256`.
- **Out-of-memory on long runs:** Lower `--workers` or lower `render.recycleEvery` (default `25000`) to recycle worker processes more often.

---

## Data-Source Compliance, Attribution & Licensing

1. **OpenStreetMap Data (ODbL 1.0):**
   - If your input vector `.pmtiles` is built from OpenStreetMap data, rendered raster tiles constitute a *Produced Work* under the [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) and **must credit OpenStreetMap** publicly wherever the map is displayed.
   - Because Meshtastic MUI displays standalone PNG tiles without rendering an HTML attribution overlay, this pipeline enables two defaults you should **keep enabled** for OSM-derived maps:
     - `attribution.bakedText`: `"© OpenStreetMap contributors"` composited bottom-right on each tile.
     - `attribution.metadataHtml`: preserved in PMTiles metadata.
   - If you extract or redistribute the underlying vector data itself (rather than only raster PNGs), full ODbL Share-Alike obligations apply to the derived database.
2. **Community Tile & Asset Servers (e.g., OSMF Japan `tile.openstreetmap.jp`):**
   - Volunteer/donation-run tile/font endpoints forbid heavy load and unapproved bulk scraping (for OSMFJ, see [Terms & Privacy](https://openstreetmap.jp/terms_and_privacy) and [OSM Wiki](https://wiki.openstreetmap.org/wiki/JA:Japan/OSMFJ_Tileserver)). This renderer blocks all `http://`/`https://` requests during rendering. Never configure external HTTP tile URLs inside the MapLibre renderer.
3. **MLIT National Land Numerical Information (`国土数値情報 行政区域データ N03`):**
   - Required only if you use `type: "jp_n03"`. Redistributed via [`smartnews-smri/japan-topography`](https://github.com/smartnews-smri/japan-topography) (**MIT License**; SmartNews attribution optional, **MLIT original data attribution mandatory** whenever boundary datasets/derivatives are cited or redistributed, e.g., `Source: MLIT National Land Numerical Information (N03)` / `出典：国土交通省「国土数値情報（行政区域データ）」`).
4. **Software & Font Licenses:**
   - Pipeline scripts in `dist/`: **MIT License**
   - `@maplibre/maplibre-gl-native`: **BSD-2-Clause**
   - `pmtiles` JS / `go-pmtiles`: **BSD-3-Clause**
   - `sharp`: **Apache-2.0** (prebuilt binary packages bundle `libvips` **LGPL-3.0-or-later** and `libimagequant` **GPL-3.0-or-later** — keep GPL obligations in mind if redistributing bundled native binaries)
   - Noto Sans fonts: **SIL Open Font License 1.1 (`OFL-1.1`)**
   - `osm-bright` sprites/style schema: **BSD-3-Clause**
   - Meshtastic `device-ui`: **GPL-3.0**
