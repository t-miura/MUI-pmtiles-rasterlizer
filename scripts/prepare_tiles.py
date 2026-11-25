#!/usr/bin/env python3
"""Enumerate strictly disjoint Web Mercator tile lists from config.json (bbox, GeoJSON, or optional Japan MLIT N03).

Third-party boundary data credit (when using source type 'jp_n03'):
- Original data: MLIT (Ministry of Land, Infrastructure, Transport and Tourism) National Land Numerical Information
  (国土交通省「国土数値情報（行政区域データ N03）」).
- Redistribution: smartnews-smri/japan-topography (MIT License).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import pathlib
import sys
import time
import urllib.error
import urllib.request

DIST_ROOT = pathlib.Path(__file__).resolve().parent.parent
HEADERS = {"User-Agent": "meshtastic-mui-pmtiles-builder/1.0"}
MIN_LAT = -85.05112878
MAX_LAT = 85.05112878


def resolve_path(raw: str | pathlib.Path, base_dir: pathlib.Path) -> pathlib.Path:
    p = pathlib.Path(raw)
    return p if p.is_absolute() else (base_dir / p).resolve()


def load_config(config_path: pathlib.Path | None) -> tuple[dict, pathlib.Path]:
    target = config_path if config_path is not None else (DIST_ROOT / "config.json")
    if not target.exists():
        raise FileNotFoundError(
            f"Config file not found: {target}. Copy config.example.json to config.json or pass --config <path>."
        )
    return json.loads(target.read_text(encoding="utf-8")), target.resolve().parent


def lonlat_to_merc_norm(lon: float, lat: float) -> tuple[float, float]:
    lat_rad = math.radians(max(MIN_LAT, min(MAX_LAT, lat)))
    mx = (lon + 180.0) / 360.0
    my = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0
    return mx, my


def lonlat_to_tile(lon: float, lat: float, z: int) -> tuple[int, int, int]:
    mx, my = lonlat_to_merc_norm(lon, lat)
    scale = 1 << z
    tx = min(scale - 1, max(0, int(math.floor(mx * scale))))
    ty = min(scale - 1, max(0, int(math.floor(my * scale))))
    return z, tx, ty


def segment_intersects_aabb(
    x1: float, y1: float, x2: float, y2: float, minx: float, miny: float, maxx: float, maxy: float
) -> bool:
    dx = x2 - x1
    dy = y2 - y1
    t0 = 0.0
    t1 = 1.0
    for p, q in ((-dx, x1 - minx), (dx, maxx - x1), (-dy, y1 - miny), (dy, maxy - y1)):
        if p == 0.0:
            if q < 0.0:
                return False
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return False
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return False
                if r < t1:
                    t1 = r
    return t0 <= t1


def normalize_geojson_features(doc: dict) -> list[dict]:
    gtype = doc.get("type")
    if gtype == "FeatureCollection":
        return list(doc.get("features") or [])
    if gtype == "Feature":
        return [doc]
    if gtype in ("Polygon", "MultiPolygon"):
        return [{"type": "Feature", "properties": {}, "geometry": doc}]
    raise ValueError(f"Unsupported GeoJSON root type: {gtype}")


def filter_features(features: list[dict], flt: dict | None) -> list[dict]:
    if not flt:
        return features
    prop = flt.get("property")
    vals = {str(v) for v in (flt.get("values") or [])}
    any_vals = {str(v) for v in (flt.get("anyPropertyValues") or [])}

    out: list[dict] = []
    for feat in features:
        props = feat.get("properties") or {}
        if prop is not None:
            pval = props.get(prop)
            if pval is not None and str(pval) in vals:
                out.append(feat)
        elif any_vals:
            fvals = {str(v) for v in props.values() if v is not None}
            if fvals & any_vals:
                out.append(feat)
        else:
            out.append(feat)
    return out


def extract_polygons_merc(features: list[dict]) -> list[list[list[tuple[float, float]]]]:
    polys: list[list[list[tuple[float, float]]]] = []
    for feat in features:
        geom = feat.get("geometry") or {}
        gtype = geom.get("type")
        coords = geom.get("coordinates") or []
        raw_polys = [coords] if gtype == "Polygon" else (coords if gtype == "MultiPolygon" else [])
        for poly in raw_polys:
            merc_rings = []
            for ring in poly:
                pts = [lonlat_to_merc_norm(pt[0], pt[1]) for pt in ring]
                if len(pts) > 1 and pts[0] == pts[-1]:
                    pts = pts[:-1]
                if len(pts) >= 3:
                    merc_rings.append(pts)
            if merc_rings:
                polys.append(merc_rings)
    return polys


def enumerate_bbox_tiles(bbox: list[float], z: int, out_set: set[int]) -> None:
    if len(bbox) != 4:
        raise ValueError(f"bbox must have 4 elements [minLon, minLat, maxLon, maxLat], got {bbox}")
    min_lon, min_lat, max_lon, max_lat = (float(x) for x in bbox)
    if not (-180.0 <= min_lon < max_lon <= 180.0):
        raise ValueError(f"Invalid bbox longitudes [minLon, maxLon]: {min_lon}, {max_lon}")
    if not (MIN_LAT <= min_lat < max_lat <= MAX_LAT):
        raise ValueError(f"Invalid bbox latitudes [minLat, maxLat]: {min_lat}, {max_lat}")

    x_min_n, y_max_n = lonlat_to_merc_norm(min_lon, min_lat)
    x_max_n, y_min_n = lonlat_to_merc_norm(max_lon, max_lat)
    scale = 1 << z
    tx0 = max(0, int(math.floor(x_min_n * scale)))
    tx1 = min(scale - 1, int(math.floor(x_max_n * scale)))
    ty0 = max(0, int(math.floor(y_min_n * scale)))
    ty1 = min(scale - 1, int(math.floor(y_max_n * scale)))
    for tx in range(tx0, tx1 + 1):
        for ty in range(ty0, ty1 + 1):
            out_set.add((tx << 20) | ty)


def enumerate_polygon_tiles(polys_merc: list[list[list[tuple[float, float]]]], z: int, out_set: set[int]) -> None:
    """Exact Liang-Barsky boundary-AABB + horizontal scanline interior enumerator."""
    scale = 1 << z
    max_idx = scale - 1

    for poly in polys_merc:
        polys_z = [[(mx * scale, my * scale) for (mx, my) in ring] for ring in poly]
        outer = polys_z[0]
        ys = [pt[1] for pt in outer]
        min_ty = max(0, int(math.floor(min(ys))))
        max_ty = min(max_idx, int(math.floor(max(ys))))

        for ring in polys_z:
            n = len(ring)
            for i in range(n):
                ax, ay = ring[i]
                bx, by = ring[(i + 1) % n]
                x_lo = max(0, int(math.floor(min(ax, bx))))
                x_hi = min(max_idx, int(math.floor(max(ax, bx))))
                y_lo = max(0, int(math.floor(min(ay, by))))
                y_hi = min(max_idx, int(math.floor(max(ay, by))))
                if x_lo == x_hi and y_lo == y_hi:
                    out_set.add((x_lo << 20) | y_lo)
                    continue
                for tx in range(x_lo, x_hi + 1):
                    for ty in range(y_lo, y_hi + 1):
                        if segment_intersects_aabb(ax, ay, bx, by, float(tx), float(ty), float(tx + 1), float(ty + 1)):
                            out_set.add((tx << 20) | ty)

        for ty in range(min_ty, max_ty + 1):
            py = ty + 0.5
            intersections: list[float] = []
            for ring in polys_z:
                n = len(ring)
                for i in range(n):
                    x1, y1 = ring[i]
                    x2, y2 = ring[(i + 1) % n]
                    if (y1 > py) != (y2 > py):
                        ix = x1 + (py - y1) * (x2 - x1) / (y2 - y1)
                        intersections.append(ix)
            if len(intersections) < 2:
                continue
            intersections.sort()
            for j in range(0, len(intersections) - 1, 2):
                x_enter = intersections[j]
                x_exit = intersections[j + 1]
                tx_start = max(0, int(math.ceil(x_enter - 0.5)))
                tx_end = min(max_idx, int(math.floor(x_exit - 0.5)))
                for tx in range(tx_start, tx_end + 1):
                    out_set.add((tx << 20) | ty)


def expand_margin(tile_set: set[int], z: int, margin: int) -> set[int]:
    if margin <= 0:
        return set(tile_set)
    max_idx = (1 << z) - 1
    out = set(tile_set)
    for packed in tile_set:
        tx = packed >> 20
        ty = packed & 0xFFFFF
        for dx in range(-margin, margin + 1):
            nx = tx + dx
            if 0 <= nx <= max_idx:
                for dy in range(-margin, margin + 1):
                    ny = ty + dy
                    if 0 <= ny <= max_idx:
                        out.add((nx << 20) | ny)
    return out


def resolve_zooms(src: dict, tier: dict) -> list[int]:
    zooms = src.get("zooms", tier.get("zooms"))
    if zooms is not None:
        zlist = [int(z) for z in zooms]
    elif "minZoom" in src or "maxZoom" in src:
        z0 = int(src["minZoom"])
        z1 = int(src["maxZoom"])
        zlist = list(range(z0, z1 + 1))
    elif "minZoom" in tier or "maxZoom" in tier:
        z0 = int(tier["minZoom"])
        z1 = int(tier["maxZoom"])
        zlist = list(range(z0, z1 + 1))
    else:
        raise ValueError(f"Tier '{tier.get('name')}' source is missing zooms or minZoom/maxZoom")

    for z in zlist:
        if z < 0 or z > 20:
            raise ValueError(f"Zoom level out of supported range [0..20]: {z}")
    return sorted(set(zlist))


def fetch_url(url: str, timeout: int = 30) -> bytes:
    for attempt in range(3):
        req = urllib.request.Request(url, headers=HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception:
            if attempt == 2:
                raise
            time.sleep(0.6 * (attempt + 1))
    raise RuntimeError(f"Unreachable fetch failure for {url}")


def ensure_n03_prefectures(codes: list[int], n03_dir: pathlib.Path, allow_download: bool) -> dict[int, pathlib.Path]:
    n03_dir.mkdir(parents=True, exist_ok=True)
    missing = [c for c in codes if not (n03_dir / f"{c:02d}.geojson").exists() or (n03_dir / f"{c:02d}.geojson").stat().st_size < 100]
    if missing:
        if not allow_download:
            raise FileNotFoundError(
                f"Missing cached N03 GeoJSON files for prefectures {missing} in {n03_dir} (--no-n03-download active)."
            )
        print(
            f"[jp_n03] downloading {len(missing)} prefecture GeoJSON(s) "
            "(Source: MLIT National Land Numerical Information N03 via smartnews-smri/japan-topography, MIT)..."
        )

        def download_one(code: int) -> None:
            out = n03_dir / f"{code:02d}.geojson"
            url = f"https://raw.githubusercontent.com/smartnews-smri/japan-topography/main/data/municipality/geojson/s0010/N03-21_{code:02d}_210101.json"
            try:
                data = fetch_url(url)
            except urllib.error.HTTPError:
                api = "https://api.github.com/repos/smartnews-smri/japan-topography/contents/data/municipality/geojson/s0010"
                items = json.loads(fetch_url(api).decode("utf-8"))
                match = next((it["download_url"] for it in items if f"_{code:02d}_" in it.get("name", "")), None)
                if not match:
                    raise RuntimeError(f"No s0010 N03 file found for prefecture {code:02d}")
                data = fetch_url(match)
            json.loads(data.decode("utf-8"))
            out.write_bytes(data)

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(download_one, missing))
    return {c: n03_dir / f"{c:02d}.geojson" for c in codes}


def parse_pref_codes(spec) -> list[int]:
    if spec == "all":
        return list(range(1, 48))
    if not isinstance(spec, list) or not spec:
        raise ValueError(f"jp_n03 'prefectures' must be 'all' or a non-empty list of codes 1..47, got {spec}")
    codes = []
    for item in spec:
        c = int(item)
        if c < 1 or c > 47:
            raise ValueError(f"Invalid Japan prefecture code (expected 1..47): {c}")
        codes.append(c)
    return sorted(set(codes))


def unpack_sorted(by_zoom: dict[int, set[int]]) -> list[list[int]]:
    tiles: list[list[int]] = []
    for z in sorted(by_zoom):
        for p in sorted(by_zoom[z]):
            tiles.append([z, p >> 20, p & 0xFFFFF])
    return tiles


def main() -> None:
    ap = argparse.ArgumentParser(description="Generate strictly disjoint tile lists from config.json.")
    ap.add_argument("--config", type=pathlib.Path, default=None)
    ap.add_argument("--out-dir", type=pathlib.Path, default=None)
    ap.add_argument("--strict-samples", action="store_true", help="Fail if any configured sample tile is uncovered")
    ap.add_argument("--dry-run", action="store_true", help="Compute counts & verify disjointness without writing files")
    ap.add_argument("--no-n03-download", action="store_true", help="Require N03 GeoJSON files to be pre-cached locally")
    args = ap.parse_args()

    t0 = time.perf_counter()
    cfg, base_dir = load_config(args.config)
    paths_cfg = cfg.get("paths", {})
    tmp_dir = resolve_path(paths_cfg.get("tmpDir", "./tmp"), base_dir)
    polygons_dir = resolve_path(paths_cfg.get("polygonsDir", "./assets/polygons"), base_dir)
    out_dir = args.out_dir or (tmp_dir / "tiles")
    n03_dir = polygons_dir / "jp_n03"

    tiers_cfg = cfg.get("tiers") or []
    if not tiers_cfg:
        raise ValueError("config.tiers is empty.")

    # Track global union per zoom for strict disjointness across all tiers
    global_seen: dict[int, set[int]] = {}
    geo_cache: dict[pathlib.Path, dict] = {}
    tier_results: list[tuple[dict, dict[int, set[int]], int]] = []
    used_n03 = False

    def read_geojson_cached(path: pathlib.Path) -> dict:
        if path not in geo_cache:
            if not path.exists():
                raise FileNotFoundError(f"GeoJSON file not found: {path}")
            geo_cache[path] = json.loads(path.read_text(encoding="utf-8"))
        return geo_cache[path]

    for tier in tiers_cfg:
        tname = tier["name"]
        sources = tier.get("sources") or []
        if not sources:
            raise ValueError(f"Tier '{tname}' has empty sources[].")

        raw_by_zoom: dict[int, set[int]] = {}
        for src in sources:
            stype = src.get("type")
            zooms = resolve_zooms(src, tier)
            margin = int(src.get("margin", 0))

            if stype == "bbox":
                bbox = src["bbox"]
                for z in zooms:
                    s: set[int] = set()
                    enumerate_bbox_tiles(bbox, z, s)
                    if margin > 0:
                        s = expand_margin(s, z, margin)
                    raw_by_zoom.setdefault(z, set()).update(s)

            elif stype == "geojson":
                gpath = resolve_path(src["path"], base_dir)
                features = normalize_geojson_features(read_geojson_cached(gpath))
                matched = filter_features(features, src.get("filter"))
                polys = extract_polygons_merc(matched)
                if not polys:
                    raise ValueError(f"GeoJSON source {gpath} (tier '{tname}') matched 0 Polygon/MultiPolygon features.")
                for z in zooms:
                    s = set()
                    enumerate_polygon_tiles(polys, z, s)
                    if margin > 0:
                        s = expand_margin(s, z, margin)
                    raw_by_zoom.setdefault(z, set()).update(s)

            elif stype == "jp_n03":
                used_n03 = True
                codes = parse_pref_codes(src.get("prefectures"))
                pref_files = ensure_n03_prefectures(codes, n03_dir, allow_download=not args.no_n03_download)
                muni_codes = {str(x) for x in (src.get("municipalityCodes") or [])}
                muni_names = {str(x) for x in (src.get("municipalityNames") or [])}

                matched_feats: list[dict] = []
                for c in codes:
                    doc = read_geojson_cached(pref_files[c])
                    for feat in doc.get("features", []):
                        if not muni_codes and not muni_names:
                            matched_feats.append(feat)
                            continue
                        props = feat.get("properties") or {}
                        ncode = str(props.get("N03_007") or "")
                        names = {str(props.get(k) or "") for k in ("N03_003", "N03_004", "N03_005")}
                        if (muni_codes and ncode in muni_codes) or (muni_names and bool(names & muni_names)):
                            matched_feats.append(feat)

                polys = extract_polygons_merc(matched_feats)
                if not polys:
                    raise ValueError(f"jp_n03 source in tier '{tname}' matched 0 features.")
                for z in zooms:
                    s = set()
                    enumerate_polygon_tiles(polys, z, s)
                    if margin > 0:
                        s = expand_margin(s, z, margin)
                    raw_by_zoom.setdefault(z, set()).update(s)

            else:
                raise ValueError(f"Unknown tier source type '{stype}' in tier '{tname}'. Expected bbox, geojson, or jp_n03.")

        # Subtract tiles already claimed by previous tiers so pmtiles merge never collides
        deduped_by_zoom: dict[int, set[int]] = {}
        removed_overlap = 0
        for z, pset in raw_by_zoom.items():
            seen_z = global_seen.setdefault(z, set())
            kept = pset - seen_z
            removed_overlap += len(pset) - len(kept)
            if kept:
                deduped_by_zoom[z] = kept
                seen_z.update(kept)

        tier_results.append((tier, deduped_by_zoom, removed_overlap))

    # Global uniqueness invariant verification
    total_sum = sum(len(pset) for _, zmap, _ in tier_results for pset in zmap.values())
    union_count = sum(len(s) for s in global_seen.values())
    assert total_sum == union_count, f"Global disjointness failure: sum={total_sum} union={union_count}"
    print(f"[disjoint] Verified 0 overlaps across {total_sum:,d} tiles in {len(tier_results)} tiers.")
    if used_n03:
        print("[credit] Boundary masks used MLIT National Land Numerical Information (N03) via smartnews-smri/japan-topography (MIT).")

    # Verify configured sample landmarks are covered
    samples = cfg.get("samples") or []
    if samples:
        missing_samples: list[str] = []
        for smp in samples:
            sz, sx, sy = lonlat_to_tile(float(smp["lon"]), float(smp["lat"]), int(smp["zoom"]))
            packed = (sx << 20) | sy
            owner = next((t["name"] for t, zmap, _ in tier_results if packed in zmap.get(sz, set())), None)
            if owner:
                print(f"[sample] {smp['name']} -> {sz}/{sx}/{sy} covered by '{owner}'")
            else:
                print(f"[sample-warn] {smp['name']} -> {sz}/{sx}/{sy} NOT covered by any tier!")
                missing_samples.append(smp["name"])
        if missing_samples and args.strict_samples:
            raise AssertionError(f"Uncovered sample coordinates: {missing_samples}")

    if args.dry_run:
        for tier, zmap, overlap in tier_results:
            counts = {str(z): len(s) for z, s in sorted(zmap.items())}
            tot = sum(len(s) for s in zmap.values())
            print(f"[dry-run] {tier['name']:24s} -> total={tot:9,d} overlap_trimmed={overlap} counts={counts}")
        return

    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_tiers = []
    for tier, zmap, overlap in tier_results:
        tname = tier["name"]
        tiles = unpack_sorted(zmap)
        counts = {str(z): len(s) for z, s in sorted(zmap.items())}
        out_path = out_dir / f"{tname}.json"
        payload = {
            "name": tname,
            "priority": tier.get("priority", 100),
            "optional": bool(tier.get("optional", False)),
            "zooms": sorted(zmap.keys()),
            "counts": counts,
            "total": len(tiles),
            "overlapTrimmed": overlap,
            "tiles": tiles,
        }
        out_path.write_text(json.dumps(payload), encoding="utf-8")
        print(f"[tier] {tname:24s} -> total={len(tiles):9,d} trimmed={overlap} counts={counts}")
        manifest_tiers.append(
            {
                "name": tname,
                "priority": payload["priority"],
                "optional": payload["optional"],
                "total": payload["total"],
                "counts": counts,
                "path": str(out_path),
            }
        )

    manifest = {
        "projectName": cfg.get("projectName", "mui_map"),
        "totalTiles": total_sum,
        "estimatedSizeRangeGiB": [round(total_sum * 2.5 * 1024 / (1024**3), 3), round(total_sum * 5.0 * 1024 / (1024**3), 3)],
        "tiers": manifest_tiers,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"[done] Prepared {len(tier_results)} tier list(s) ({total_sum:,d} tiles) in {time.perf_counter() - t0:.2f}s")


if __name__ == "__main__":
    main()
