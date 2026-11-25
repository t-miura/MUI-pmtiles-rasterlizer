#!/usr/bin/env python3
"""Optionally cache local MapLibre sprites and SDF font glyph blocks for offline rendering.

Compliance notice:
- Volunteer/community map servers (such as OSMF Japan tile.openstreetmap.jp) prohibit heavy use and bulk scraping.
- Prefer generating SDF glyph PBFs locally from SIL OFL-1.1 fonts (e.g. Noto Sans / Noto Sans JP) and copying
  osm-bright sprites from openmaptiles/osm-bright-gl-style (BSD-3-Clause), or pointing URLs at your own mirror.
- When remote URLs are used, this script enforces low concurrency (1-4), optional request delays, and permanent
  local caching so repeat runs make zero network requests.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import pathlib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

DIST_ROOT = pathlib.Path(__file__).resolve().parent.parent
HEADERS = {"User-Agent": "meshtastic-mui-pmtiles-builder/1.0"}

SCRIPT_RANGES: dict[str, list[tuple[int, int]]] = {
    "latin": [(s, s + 255) for s in list(range(0, 1024, 256)) + list(range(8192, 10240, 256))],
    "cyrillic": [(s, s + 255) for s in range(1024, 1280, 256)],
    "greek": [(s, s + 255) for s in range(768, 1024, 256)],
    "cjk": [
        (s, s + 255)
        for s in (
            list(range(12288, 13312, 256))
            + list(range(19968, 40960, 256))
            + list(range(63744, 64256, 256))
            + list(range(65280, 65536, 256))
        )
    ],
}


def resolve_path(raw: str | None, base_dir: pathlib.Path) -> pathlib.Path | None:
    if not raw:
        return None
    p = pathlib.Path(raw)
    return p if p.is_absolute() else (base_dir / p).resolve()


def load_config(config_path: pathlib.Path | None) -> tuple[dict, pathlib.Path]:
    if config_path and config_path.exists():
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
        return cfg, config_path.resolve().parent
    default_cfg = DIST_ROOT / "config.json"
    if config_path is None and default_cfg.exists():
        cfg = json.loads(default_cfg.read_text(encoding="utf-8"))
        return cfg, default_cfg.parent
    return {}, DIST_ROOT


def build_ranges(scripts: list[str]) -> list[tuple[int, int]]:
    if "all" in scripts:
        selected = list(SCRIPT_RANGES.keys())
    else:
        selected = scripts
    seen: set[tuple[int, int]] = set()
    ordered: list[tuple[int, int]] = []
    for name in selected:
        key = name.strip().lower()
        if not key:
            continue
        if key not in SCRIPT_RANGES:
            raise ValueError(f"Unknown script preset '{name}'. Supported: {', '.join(SCRIPT_RANGES)}, all")
        for rng in SCRIPT_RANGES[key]:
            if rng not in seen:
                seen.add(rng)
                ordered.append(rng)
    return sorted(ordered)


def download_bytes(url: str, retries: int = 3) -> tuple[int, bytes | None]:
    for attempt in range(retries):
        req = urllib.request.Request(url, headers=HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return 404, None
            if attempt + 1 == retries:
                raise
        except Exception:
            if attempt + 1 == retries:
                raise
        time.sleep(0.5 * (attempt + 1))
    return 0, None


def validate_local_assets(sprites_dir: pathlib.Path, fonts_dir: pathlib.Path, fontstacks: list[str]) -> tuple[bool, list[str]]:
    issues: list[str] = []
    sprite_json = sprites_dir / "sprite.json"
    sprite_png = sprites_dir / "sprite.png"
    if not sprite_json.exists() or sprite_json.stat().st_size == 0:
        issues.append(f"Missing sprite.json at {sprite_json}")
    else:
        try:
            json.loads(sprite_json.read_text(encoding="utf-8"))
        except Exception as exc:
            issues.append(f"Invalid JSON in {sprite_json}: {exc}")
    if not sprite_png.exists() or sprite_png.stat().st_size == 0:
        issues.append(f"Missing sprite.png at {sprite_png}")

    for fs in fontstacks:
        fs_dir = fonts_dir / fs
        pbfs = list(fs_dir.glob("*.pbf")) if fs_dir.exists() else []
        if not pbfs:
            issues.append(f"No .pbf glyph files found for fontstack '{fs}' in {fs_dir}")

    return len(issues) == 0, issues


def fetch_sprites(base_sprite_url: str, sprites_dir: pathlib.Path, delay_sec: float) -> None:
    sprites_dir.mkdir(parents=True, exist_ok=True)
    base = base_sprite_url.rstrip("/")
    for name in ("sprite.json", "sprite.png"):
        out = sprites_dir / name
        if out.exists() and out.stat().st_size > 0:
            print(f"[sprite] cached: {out.name} ({out.stat().st_size} bytes)")
            continue
        url = f"{base}/{name}"
        status, data = download_bytes(url)
        if status != 200 or not data:
            raise RuntimeError(f"Failed to download {url}: status={status}")
        out.write_bytes(data)
        print(f"[sprite] downloaded: {out.name} ({len(data)} bytes)")
        if delay_sec > 0:
            time.sleep(delay_sec)

    json.loads((sprites_dir / "sprite.json").read_text(encoding="utf-8"))


def fetch_glyph(task: tuple[str, str, int, int, pathlib.Path, float]) -> str:
    base_fonts_url, fontstack, start, end, fonts_dir, delay_sec = task
    out_dir = fonts_dir / fontstack
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{start}-{end}.pbf"
    missing_marker = out_dir / f"{start}-{end}.missing"
    if out.exists() and out.stat().st_size > 0:
        return "cached"
    if missing_marker.exists():
        return "missing_cached"

    encoded_font = urllib.parse.quote(fontstack)
    url = f"{base_fonts_url.rstrip('/')}/{encoded_font}/{start}-{end}.pbf"
    status, data = download_bytes(url)
    if delay_sec > 0:
        time.sleep(delay_sec)
    if status == 404:
        missing_marker.write_text("", encoding="utf-8")
        return "404"
    if status != 200 or data is None:
        raise RuntimeError(f"Unexpected status {status} for {url}")
    out.write_bytes(data)
    return "downloaded"


def main() -> None:
    ap = argparse.ArgumentParser(description="Cache offline sprites and SDF glyph PBFs.")
    ap.add_argument("--config", type=pathlib.Path, default=None)
    ap.add_argument("--sprite-base-url", default=None)
    ap.add_argument("--font-base-url", default=None)
    ap.add_argument("--fontstacks", default=None, help="Comma-separated fontstack names")
    ap.add_argument("--scripts", default=None, help="Comma-separated Unicode range presets: latin,cyrillic,greek,cjk,all")
    ap.add_argument("--concurrency", type=int, default=None, help="Parallel downloads (clamped 1..4)")
    ap.add_argument("--delay-ms", type=int, default=None, help="Delay per request in ms")
    ap.add_argument("--sprites-dir", type=pathlib.Path, default=None)
    ap.add_argument("--fonts-dir", type=pathlib.Path, default=None)
    ap.add_argument("--check-only", action="store_true", help="Only verify cached offline assets without fetching")
    args = ap.parse_args()

    cfg, base_dir = load_config(args.config)
    paths_cfg = cfg.get("paths", {})
    assets_cfg = cfg.get("assets", {})

    sprites_dir = args.sprites_dir or resolve_path(paths_cfg.get("spritesDir", "./assets/sprites"), base_dir)
    fonts_dir = args.fonts_dir or resolve_path(paths_cfg.get("fontsDir", "./assets/fonts"), base_dir)
    fontstacks = (
        [s.strip() for s in args.fontstacks.split(",") if s.strip()]
        if args.fontstacks
        else list(assets_cfg.get("fontstacks") or ["Noto Sans Regular", "Noto Sans Bold"])
    )
    scripts = (
        [s.strip() for s in args.scripts.split(",") if s.strip()]
        if args.scripts
        else list(assets_cfg.get("scripts") or ["latin"])
    )
    sprite_url = (args.sprite_base_url if args.sprite_base_url is not None else assets_cfg.get("spriteBaseUrl", "")).strip()
    font_url = (args.font_base_url if args.font_base_url is not None else assets_cfg.get("fontBaseUrl", "")).strip()
    concurrency = max(1, min(4, int(args.concurrency if args.concurrency is not None else assets_cfg.get("concurrency", 2))))
    delay_sec = max(0, int(args.delay_ms if args.delay_ms is not None else assets_cfg.get("delayMs", 100))) / 1000.0

    ok, issues = validate_local_assets(sprites_dir, fonts_dir, fontstacks)
    if args.check_only or (not sprite_url and not font_url):
        if ok:
            print(f"[assets] offline sprites ({sprites_dir}) and fonts ({fonts_dir}) already cached and ready.")
            return
        print("[assets] Local offline assets are incomplete:", file=sys.stderr)
        for item in issues:
            print(f"  - {item}", file=sys.stderr)
        print(
            "\nProvide local assets directly (recommended: openmaptiles/osm-bright-gl-style sprites + locally generated\n"
            "SDF PBF glyphs from SIL OFL-1.1 Noto Sans TTFs via build_pbf_glyphs/font-maker), OR set an authorized\n"
            "assets.spriteBaseUrl & assets.fontBaseUrl in config.json (avoid bulk scraping volunteer servers).",
            file=sys.stderr,
        )
        sys.exit(1)

    if sprite_url:
        fetch_sprites(sprite_url, sprites_dir, delay_sec)

    if font_url:
        ranges = build_ranges(scripts)
        tasks = [(font_url, fs, s, e, fonts_dir, delay_sec) for fs in fontstacks for (s, e) in ranges]
        print(f"[fonts] checking/fetching {len(tasks)} blocks across {len(fontstacks)} fontstacks (concurrency={concurrency})...")
        counts = {"downloaded": 0, "cached": 0, "404": 0, "missing_cached": 0}
        with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
            for res in pool.map(fetch_glyph, tasks):
                counts[res] = counts.get(res, 0) + 1
        print(f"[fonts] done: {counts}")

    ok_after, issues_after = validate_local_assets(sprites_dir, fonts_dir, fontstacks)
    if not ok_after:
        for item in issues_after:
            print(f"[assets-error] {item}", file=sys.stderr)
        sys.exit(1)
    for fs in fontstacks:
        pbfs = list((fonts_dir / fs).glob("*.pbf"))
        total_kb = sum(p.stat().st_size for p in pbfs) / 1024.0
        print(f"  {fs}: {len(pbfs)} .pbf files ({total_kb:.1f} KB)")


if __name__ == "__main__":
    main()
