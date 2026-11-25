#!/usr/bin/env python3
"""Post-process an OpenMapTiles/osm-bright style JSON into a 320x240 RGB565 8-bit PNG MapLibre style.

Notes on schema compatibility:
- Tuned for OpenMapTiles / Tilemaker / osm-bright layer IDs (e.g. road_minor, building, poi_transit, place_city).
- Applies a -1 zoom shift to layer minzoom/maxzoom and interpolation/step stops so 256x256 @1x slippy tiles match
  standard 512px web zooms.
- If your vector PMTiles uses a different schema (e.g. Protomaps Basemaps), either supply a custom offline style
  with config.style.skipBuild = true or adapt the layer overrides below.
"""

from __future__ import annotations

import argparse
import copy
import json
import pathlib
import re

DIST_ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_OSM_ATTR = '<a href="https://www.openstreetmap.org/copyright">&copy; OpenStreetMap contributors</a>'


def resolve_path(raw: str | pathlib.Path, base_dir: pathlib.Path) -> pathlib.Path:
    p = pathlib.Path(raw)
    return p if p.is_absolute() else (base_dir / p).resolve()


def load_config(config_path: pathlib.Path | None) -> tuple[dict, pathlib.Path]:
    if config_path and config_path.exists():
        return json.loads(config_path.read_text(encoding="utf-8")), config_path.resolve().parent
    default_cfg = DIST_ROOT / "config.json"
    if config_path is None and default_cfg.exists():
        return json.loads(default_cfg.read_text(encoding="utf-8")), default_cfg.parent
    return {}, DIST_ROOT


def strip_name_ja_predicate(flt):
    """Remove ['!has', 'name:ja'] or ['has', 'name:ja'] clauses from filter expressions."""
    if not isinstance(flt, list):
        return flt
    if flt == ["!has", "name:ja"] or flt == ["has", "name:ja"]:
        return None
    out = []
    for item in flt:
        cleaned = strip_name_ja_predicate(item)
        if cleaned is not None:
            out.append(cleaned)
    if len(out) == 2 and out[0] == "all":
        return out[1]
    return out


def has_name_ja_required(flt) -> bool:
    if isinstance(flt, list):
        if flt == ["has", "name:ja"]:
            return True
        return any(has_name_ja_required(x) for x in flt)
    return False


def shift_stops_dict(obj: dict, delta: int) -> dict:
    res = copy.deepcopy(obj)
    if "stops" in res and isinstance(res["stops"], list):
        shifted = []
        for pair in res["stops"]:
            z, val = pair[0], pair[1]
            nz = max(0, z + delta)
            if shifted and shifted[-1][0] == nz:
                shifted[-1] = [nz, val]
            else:
                shifted.append([nz, val])
        res["stops"] = shifted
    return res


def shift_expr_zooms(expr, delta: int):
    if isinstance(expr, dict):
        if "stops" in expr:
            return shift_stops_dict(expr, delta)
        return {k: shift_expr_zooms(v, delta) for k, v in expr.items()}
    if isinstance(expr, list) and len(expr) >= 5:
        op = expr[0]
        if op == "interpolate" and expr[2] == ["zoom"]:
            head = expr[:3]
            pairs = []
            for i in range(3, len(expr), 2):
                nz = max(0, expr[i] + delta)
                val = expr[i + 1]
                if pairs and pairs[-1][0] == nz:
                    pairs[-1] = (nz, val)
                else:
                    pairs.append((nz, val))
            flat = list(head)
            for nz, val in pairs:
                flat.extend([nz, val])
            return flat
        if op == "step" and expr[1] == ["zoom"]:
            head = expr[:3]
            pairs = []
            for i in range(3, len(expr), 2):
                nz = max(0, expr[i] + delta)
                val = expr[i + 1]
                if pairs and pairs[-1][0] == nz:
                    pairs[-1] = (nz, val)
                else:
                    pairs.append((nz, val))
            flat = list(head)
            for nz, val in pairs:
                flat.extend([nz, val])
            return flat
        return [shift_expr_zooms(x, delta) for x in expr]
    return expr


def shift_style_zooms(style: dict, delta: int = -1) -> None:
    for layer in style["layers"]:
        if "minzoom" in layer and isinstance(layer["minzoom"], (int, float)):
            layer["minzoom"] = max(0, layer["minzoom"] + delta)
        if "maxzoom" in layer and isinstance(layer["maxzoom"], (int, float)):
            layer["maxzoom"] = max(0, layer["maxzoom"] + delta)
        for sec in ("layout", "paint"):
            if sec in layer and isinstance(layer[sec], dict):
                for k, v in list(layer[sec].items()):
                    layer[sec][k] = shift_expr_zooms(v, delta)


def road_width_expr(z14: float, z16: float, z17: float, z18: float, z12: float | None = None) -> list:
    stops: list = []
    if z12 is not None:
        stops.extend([12, z12])
    stops.extend([14, z14, 16, z16, 17, z17, 18, z18])
    return ["interpolate", ["linear"], ["zoom"], *stops]


def clean_rgba_str(val):
    if isinstance(val, str):
        m = re.match(r"^\s*rgba\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*[\d.]+\s*\)\s*$", val)
        if m:
            r, g, b = int(m.group(1)), int(m.group(2)), int(m.group(3))
            return f"#{r:02x}{g:02x}{b:02x}"
    return val


def build_style(
    src_style_path: pathlib.Path,
    out_style_path: pathlib.Path,
    *,
    style_name: str,
    buildings_mode: str,
    source_name: str,
    vector_maxzoom: int,
    attribution_override: str | None,
    font_regular: str,
    font_bold: str,
    strip_name_ja: bool,
    roads_minor_minzoom: int,
) -> dict:
    src = json.loads(src_style_path.read_text(encoding="utf-8"))
    out = copy.deepcopy(src)

    src_sources = src.get("sources", {})
    orig_attr = ""
    if source_name in src_sources:
        orig_attr = (src_sources[source_name].get("attribution") or "").strip()
    elif src_sources:
        first_src = next(iter(src_sources.values()))
        orig_attr = (first_src.get("attribution") or "").strip()

    attribution = (attribution_override or "").strip() or orig_attr or DEFAULT_OSM_ATTR

    out["name"] = style_name
    out["pitch"] = 0
    out["bearing"] = 0
    out["sprite"] = "local://sprites/sprite"
    out["glyphs"] = "local://fonts/{fontstack}/{range}.pbf"
    out["sources"] = {
        source_name: {
            "type": "vector",
            "tiles": [f"pmtiles://{source_name}/{{z}}/{{x}}/{{y}}.pbf"],
            "minzoom": 0,
            "maxzoom": int(vector_maxzoom),
            "tileSize": 512,
            "attribution": attribution,
        }
    }

    drop_ids = {
        "building-3d",
        "highway-shield-us-interstate",
        "highway-shield-us-other",
        "road_oneway",
        "road_oneway_opposite",
        "poi_z14",
        "poi_z15",
        "poi_z16",
        "poi_z16_subclass",
        "landcover_snowland",
    }
    if buildings_mode == "none":
        drop_ids.add("building")

    new_layers: list[dict] = []
    deferred_station_layer: dict | None = None
    inserted_park_fill = False
    inserted_shtf_poi = False
    tuned_hits = 0

    for layer in out.get("layers", []):
        lid = layer["id"]
        if lid in drop_ids:
            continue
        if strip_name_ja and (lid.endswith("-ja") or has_name_ja_required(layer.get("filter"))):
            continue

        layer = copy.deepcopy(layer)
        if "source" in layer:
            layer["source"] = source_name

        layout = layer.setdefault("layout", {})
        paint = layer.setdefault("paint", {})

        if strip_name_ja and "filter" in layer:
            cleaned = strip_name_ja_predicate(layer["filter"])
            if cleaned is not None:
                layer["filter"] = cleaned

        if lid == "park_outline" and not inserted_park_fill:
            new_layers.append(
                {
                    "id": "park_fill",
                    "type": "fill",
                    "source": source_name,
                    "source-layer": "park",
                    "layout": {"visibility": "visible"},
                    "paint": {"fill-color": "#b7e4a8", "fill-antialias": False},
                }
            )
            inserted_park_fill = True

        # Background, landcover, landuse & buildings
        if lid == "background":
            paint["background-color"] = "#f4f1ea"
            tuned_hits += 1
        elif lid == "landcover_cropland":
            layer["maxzoom"] = 8
            layer["paint"] = {"fill-color": "#ece4c0", "fill-antialias": False}
            tuned_hits += 1
        elif lid == "landcover_grassland":
            layer["maxzoom"] = 8
            layer["paint"] = {"fill-color": "#cde3b4", "fill-antialias": False}
            tuned_hits += 1
        elif lid == "landcover_scrubland":
            layer["maxzoom"] = 8
            layer["paint"] = {"fill-color": "#c3dfb0", "fill-antialias": False}
            tuned_hits += 1
        elif lid == "landcover_treeland":
            layer["maxzoom"] = 8
            layer["paint"] = {"fill-color": "#c0dca9", "fill-antialias": False}
            tuned_hits += 1
        elif lid == "landcover_forestland":
            layer["maxzoom"] = 8
            layer["paint"] = {"fill-color": "#b4d69e", "fill-antialias": False}
            tuned_hits += 1
        elif lid == "landcover_wood":
            layer["paint"] = {"fill-color": "#c5e1ae", "fill-antialias": False}
            tuned_hits += 1
        elif lid == "landcover_grass":
            layer["paint"] = {"fill-color": "#b7e4a8", "fill-antialias": False}
            tuned_hits += 1
        elif lid == "park_outline":
            layer["paint"] = {"line-color": "#8dc27d", "line-width": 1.0, "line-dasharray": [2, 2]}
            tuned_hits += 1
        elif lid == "landuse_residential":
            layer["maxzoom"] = 8
            layer["paint"] = {"fill-color": "#eae4d6", "fill-antialias": False}
            tuned_hits += 1
        elif lid == "landuse_hospital":
            layer["paint"] = {"fill-color": "#f7d8d2", "fill-antialias": False}
            tuned_hits += 1
        elif lid in ("landuse_school", "landuse_stadium"):
            layer["paint"] = {"fill-color": "#eae6c5", "fill-antialias": False}
            tuned_hits += 1
        elif lid == "landuse_cemetery":
            layer["paint"] = {"fill-color": "#d9e0c5", "fill-antialias": False}
            tuned_hits += 1
        elif lid in ("landuse_garages", "landuse_dam", "aeroway_fill"):
            layer["paint"] = {"fill-color": "#e2dfd7", "fill-antialias": False}
            tuned_hits += 1
        elif lid == "landcover_sand":
            layer["paint"] = {"fill-color": "#ede2a8", "fill-antialias": False}
            tuned_hits += 1
        elif lid == "landcover_sand_outline":
            layer["paint"] = {"line-color": "#ede2a8", "line-width": 1.5}
            tuned_hits += 1
        elif lid in ("water", "water_intermittent"):
            layer["paint"] = {"fill-color": "#68b5e8", "fill-antialias": True}
            tuned_hits += 1
        elif lid in ("waterway_river", "waterway_river_intermittent"):
            paint["line-color"] = "#68b5e8"
            paint["line-width"] = ["interpolate", ["linear"], ["zoom"], 10, 0.8, 14, 2.0, 18, 4.5]
            tuned_hits += 1
        elif lid in ("waterway_other", "waterway_other_intermittent", "waterway_tunnel", "waterway-bridge"):
            paint["line-color"] = "#68b5e8"
            paint["line-width"] = ["interpolate", ["linear"], ["zoom"], 12, 0.8, 14, 1.5, 18, 3.5]
            tuned_hits += 1
        elif lid == "waterway-bridge-case":
            paint["line-color"] = "#666666"
            tuned_hits += 1
        elif lid == "road_area_pier":
            layer["paint"] = {"fill-color": "#eae5da", "fill-antialias": False}
            tuned_hits += 1
        elif lid == "road_area_bridge":
            layer["paint"] = {"fill-color": "#e5e0d5", "fill-antialias": False}
            tuned_hits += 1
        elif lid == "road_area_pattern":
            layer["paint"] = {"fill-color": "#ebe7dc", "fill-antialias": False}
            tuned_hits += 1
        elif lid == "building" and buildings_mode == "z17":
            layer.pop("maxzoom", None)
            layer["minzoom"] = 17
            layer["paint"] = {"fill-color": "#e2dcd0", "fill-antialias": False}
            tuned_hits += 1

        # Road hierarchy
        elif lid in ("road_path_pedestrian-copy", "bridge_path_pedestrian", "tunnel_path_pedestrian"):
            layer["minzoom"] = 15
            paint["line-color"] = "#d8d3c8" if "tunnel" not in lid else "#ccc7bc"
            paint["line-width"] = road_width_expr(1.0, 1.5, 2.0, 2.5)
            paint["line-dasharray"] = [2, 1.5]
            tuned_hits += 1
        elif lid == "bridge_path_pedestrian_casing":
            layer["minzoom"] = 15
            paint["line-color"] = "#888888"
            paint["line-width"] = road_width_expr(2.0, 2.8, 3.5, 4.2)
            paint.pop("line-dasharray", None)
            tuned_hits += 1
        elif lid in (
            "road_service_track",
            "road_service_track_construction",
            "bridge_service_track",
            "bridge_service_track_construction",
            "tunnel_service_track",
            "tunnel_service_track_construction",
        ):
            layer["minzoom"] = 15
            paint["line-color"] = "#ffffff" if "tunnel" not in lid else "#eae6dd"
            paint["line-width"] = road_width_expr(1.0, 1.8, 2.5, 3.5)
            tuned_hits += 1
        elif lid in ("road_service_track_casing", "bridge_service_track_casing", "tunnel_service_track_casing"):
            layer["minzoom"] = 15
            paint["line-color"] = "#888888"
            paint["line-width"] = road_width_expr(2.0, 3.2, 4.2, 5.5)
            tuned_hits += 1
        elif lid in (
            "road_minor",
            "road_minor_construction",
            "bridge_minor",
            "bridge_minor_construction",
            "tunnel_minor",
            "tunnel_minor_construction",
        ):
            layer["minzoom"] = int(roads_minor_minzoom)
            paint.pop("line-blur", None)
            paint["line-opacity"] = 1
            paint["line-color"] = "#ffffff" if "tunnel" not in lid else "#e8e4da"
            paint["line-width"] = road_width_expr(1.5, 2.8, 3.6, 5.0)
            tuned_hits += 1
        elif lid in ("road_minor_casing", "bridge_street_casing", "tunnel_street_casing"):
            layer["minzoom"] = int(roads_minor_minzoom)
            paint["line-opacity"] = 1
            paint["line-color"] = "#777777"
            paint["line-width"] = road_width_expr(3.0, 4.8, 5.8, 7.5)
            tuned_hits += 1
        elif lid in ("road_link", "bridge_link", "tunnel_link"):
            layer["minzoom"] = 13
            paint["line-color"] = "#f7b249"
            paint["line-width"] = road_width_expr(2.2, 3.5, 4.5, 6.0, z12=1.2)
            tuned_hits += 1
        elif lid in ("road_link_casing", "bridge_link_casing", "tunnel_link_casing"):
            layer["minzoom"] = 13
            paint["line-opacity"] = 1
            paint["line-color"] = "#555555"
            paint["line-width"] = road_width_expr(3.6, 5.5, 6.5, 8.2, z12=2.2)
            tuned_hits += 1
        elif lid in (
            "road_secondary_tertiary",
            "road_secondary_tertiary_construction",
            "bridge_secondary_tertiary",
            "bridge_secondary_tertiary_construction",
            "tunnel_secondary_tertiary",
            "tunnel_secondary_tertiary_construction",
        ):
            paint["line-color"] = "#f7b249" if "tunnel" not in lid else "#f5cb86"
            paint["line-width"] = ["interpolate", ["linear"], ["zoom"], 8, 0.8, 12, 2.0, 14, 3.4, 16, 4.8, 17, 6.0, 18, 8.0]
            tuned_hits += 1
        elif lid in ("road_secondary_tertiary_casing-copy", "bridge_secondary_tertiary_casing", "tunnel_secondary_tertiary_casing"):
            paint["line-opacity"] = 1
            paint["line-color"] = "#555555"
            paint["line-width"] = ["interpolate", ["linear"], ["zoom"], 8, 1.4, 12, 3.2, 14, 5.0, 16, 6.8, 17, 8.2, 18, 10.5]
            tuned_hits += 1
        elif lid in (
            "road_trunk_primary",
            "road_trunk_primary_construction",
            "road_trunk_primary_link",
            "bridge_trunk_primary",
            "bridge_trunk_primary_construction",
            "tunnel_trunk_primary",
            "tunnel_trunk_primary_construction",
        ):
            paint["line-color"] = "#e86a58" if "tunnel" not in lid else "#eb988a"
            paint["line-width"] = ["interpolate", ["linear"], ["zoom"], 6, 0.8, 10, 2.2, 14, 4.2, 16, 6.0, 17, 7.5, 18, 9.5]
            tuned_hits += 1
        elif lid in (
            "road_trunk_primary_casing",
            "road_trunk_primary_link_casing",
            "bridge_trunk_primary_casing",
            "tunnel_trunk_primary_casing",
        ):
            paint["line-opacity"] = 1
            paint["line-color"] = "#444444"
            paint["line-width"] = ["interpolate", ["linear"], ["zoom"], 6, 1.4, 10, 3.4, 14, 6.0, 16, 8.2, 17, 9.8, 18, 12.0]
            tuned_hits += 1
        elif lid in (
            "road_motorway",
            "road_motorway_construction",
            "road_motorway_link",
            "bridge_motorway",
            "bridge_motorway_construction",
            "bridge_motorway_link",
            "tunnel_motorway",
            "tunnel_motorway_construction",
            "tunnel_motorway_link",
        ):
            paint["line-color"] = "#3a86d6" if "tunnel" not in lid else "#78aee3"
            paint["line-width"] = ["interpolate", ["linear"], ["zoom"], 5, 1.0, 10, 2.5, 14, 4.8, 16, 6.5, 17, 8.0, 18, 10.0]
            tuned_hits += 1
        elif lid in (
            "road_motorway_casing",
            "road_motorway_link_casing",
            "bridge_motorway_casing",
            "bridge_motorway_link_casing",
            "tunnel_motorway_casing",
            "tunnel_motorway_link_casing",
        ):
            paint["line-opacity"] = 1
            paint["line-color"] = "#224466"
            paint["line-width"] = ["interpolate", ["linear"], ["zoom"], 5, 1.8, 10, 3.8, 14, 6.8, 16, 8.8, 17, 10.5, 18, 12.8]
            tuned_hits += 1
        elif lid in ("road_major_rail", "bridge_major_rail", "tunnel_major_rail"):
            layer["minzoom"] = 12
            layout["visibility"] = "visible"
            paint.pop("line-blur", None)
            paint["line-opacity"] = 1
            paint["line-color"] = "#222222" if "tunnel" not in lid else "#666666"
            paint["line-width"] = ["interpolate", ["linear"], ["zoom"], 12, 2.5, 14, 3.5, 16, 4.5, 18, 5.5]
            tuned_hits += 1
        elif lid in ("road_major_rail_hatching", "bridge_major_rail_hatching", "tunnel_major_rail_hatching"):
            layer["minzoom"] = 12
            layout["visibility"] = "visible"
            paint.pop("line-blur", None)
            paint["line-opacity"] = 1
            paint["line-color"] = "#ffffff"
            paint["line-width"] = ["interpolate", ["linear"], ["zoom"], 12, 1.5, 14, 2.2, 16, 3.0, 18, 3.8]
            paint["line-dasharray"] = [4, 4]
            tuned_hits += 1
        elif lid.startswith("boundary_"):
            paint["line-color"] = "#6a6875"
            paint["line-opacity"] = 1
            tuned_hits += 1

        # Symbol layers
        if layer.get("type") == "symbol":
            if lid in ("poi_transit", "road_label", "place_city", "place_town", "state"):
                layout["text-font"] = [font_bold]
            else:
                layout["text-font"] = [font_regular]

            layout.pop("text-transform", None)
            layout.pop("text-letter-spacing", None)
            paint["text-halo-blur"] = 0
            paint["text-opacity"] = 1

            if lid == "poi_transit":
                layer["minzoom"] = 13
                layer["filter"] = ["all", ["==", "class", "railway"], ["==", "subclass", "station"]]
                layout.update(
                    {
                        "visibility": "visible",
                        "icon-image": "railway_11",
                        "icon-size": 1.0,
                        "text-field": "{name}",
                        "text-font": [font_bold],
                        "text-size": ["interpolate", ["linear"], ["zoom"], 13, 12, 16, 14],
                        "text-anchor": "left",
                        "text-offset": [0.9, 0],
                        "text-padding": 6,
                        "text-max-width": 8,
                        "text-line-height": 1.2,
                        "text-allow-overlap": False,
                        "symbol-sort-key": 1,
                    }
                )
                paint.update(
                    {
                        "text-color": "#111111",
                        "text-halo-color": "#ffffff",
                        "text-halo-width": 2.0,
                        "text-halo-blur": 0,
                        "icon-opacity": 1,
                    }
                )
                deferred_station_layer = layer
                if not inserted_shtf_poi:
                    new_layers.append(
                        {
                            "id": "poi_shtf",
                            "type": "symbol",
                            "source": source_name,
                            "source-layer": "poi",
                            "minzoom": 15,
                            "layout": {
                                "visibility": "visible",
                                "icon-image": [
                                    "match",
                                    ["get", "subclass"],
                                    "police",
                                    "police_11",
                                    "fire_station",
                                    "fire_station_11",
                                    "shelter",
                                    "campsite_11",
                                    "convenience",
                                    "shop_11",
                                    [
                                        "match",
                                        ["get", "class"],
                                        "hospital",
                                        "hospital_11",
                                        "school",
                                        "school_11",
                                        "college",
                                        "college_11",
                                        "park",
                                        "park_11",
                                        "marker_11",
                                    ],
                                ],
                                "icon-size": 0.9,
                                "text-field": "{name}",
                                "text-font": [font_regular],
                                "text-size": ["interpolate", ["linear"], ["zoom"], 15, 11, 18, 12],
                                "text-anchor": "top",
                                "text-offset": [0, 0.7],
                                "text-padding": 6,
                                "text-max-width": 8,
                                "text-allow-overlap": False,
                                "symbol-sort-key": 10,
                            },
                            "paint": {
                                "text-color": "#111111",
                                "text-halo-color": "#ffffff",
                                "text-halo-width": 1.5,
                                "text-halo-blur": 0,
                            },
                            "filter": [
                                "all",
                                ["==", "$type", "Point"],
                                ["any", ["!has", "level"], ["==", "level", 0]],
                                [
                                    "any",
                                    ["in", "class", "hospital", "school", "college", "park"],
                                    ["in", "subclass", "police", "fire_station", "shelter", "convenience"],
                                ],
                            ],
                        }
                    )
                    inserted_shtf_poi = True
                continue
            elif lid == "road_label":
                layer["minzoom"] = int(roads_minor_minzoom)
                layer["filter"] = ["all", ["has", "name"]]
                layout.update(
                    {
                        "visibility": "visible",
                        "text-field": "{name}",
                        "text-font": [font_bold],
                        "text-size": ["interpolate", ["linear"], ["zoom"], 14, 11, 17, 13],
                        "text-padding": 6,
                        "symbol-placement": "line",
                        "symbol-sort-key": 5,
                    }
                )
                paint.update(
                    {
                        "text-color": "#1a1a1a",
                        "text-halo-color": "#ffffff",
                        "text-halo-width": 1.5,
                        "text-halo-blur": 0,
                    }
                )
                tuned_hits += 1
            elif lid == "highway-shield":
                layer["minzoom"] = 11
                layout["text-size"] = 10
                layout["icon-size"] = 1.15
                paint["text-color"] = "#111111"
                tuned_hits += 1
            elif lid == "place_city":
                layer["minzoom"] = 5
                layout["icon-image"] = ["step", ["zoom"], "circle_stroked_11", 10, ""]
                layout["text-size"] = ["interpolate", ["linear"], ["zoom"], 6, 12, 11, 16]
                layout["text-padding"] = 6
                layout["symbol-sort-key"] = 2
                paint.update({"text-color": "#111111", "text-halo-color": "#ffffff", "text-halo-width": 1.8})
                tuned_hits += 1
            elif lid == "place_town":
                layer["minzoom"] = 9
                layout["icon-image"] = ""
                layout["text-size"] = ["interpolate", ["linear"], ["zoom"], 9, 12, 14, 14]
                layout["text-padding"] = 6
                layout["symbol-sort-key"] = 3
                paint.update({"text-color": "#111111", "text-halo-color": "#ffffff", "text-halo-width": 1.5})
                tuned_hits += 1
            elif lid == "place_village":
                layer["minzoom"] = 12
                layout["text-size"] = ["interpolate", ["linear"], ["zoom"], 12, 11, 15, 13]
                layout["text-padding"] = 6
                layout["symbol-sort-key"] = 6
                paint.update({"text-color": "#1a1a1a", "text-halo-color": "#ffffff", "text-halo-width": 1.5})
                tuned_hits += 1
            elif lid == "place_other":
                layer["minzoom"] = 14
                layout["text-size"] = ["interpolate", ["linear"], ["zoom"], 14, 11, 17, 12]
                layout["text-padding"] = 6
                layout["symbol-sort-key"] = 8
                paint.update({"text-color": "#222222", "text-halo-color": "#ffffff", "text-halo-width": 1.5})
                tuned_hits += 1
            elif lid.startswith("water_name"):
                layout["text-size"] = 11
                layout["text-padding"] = 6
                paint.update({"text-color": "#1b4f8a", "text-halo-color": "#ffffff", "text-halo-width": 1.5})
                tuned_hits += 1
            elif lid == "airport-label-major":
                layout["text-size"] = 12
                layout["text-padding"] = 6
                paint.update({"text-color": "#111111", "text-halo-color": "#ffffff", "text-halo-width": 1.5})
                tuned_hits += 1
            elif lid == "state":
                layout["text-size"] = ["interpolate", ["linear"], ["zoom"], 4, 11, 6, 14]
                layout["text-padding"] = 6
                paint.update({"text-color": "#111111", "text-halo-color": "#ffffff", "text-halo-width": 1.5})
                tuned_hits += 1
            elif lid.startswith("country_") or lid == "continent":
                layout["text-size"] = 12
                layout["text-padding"] = 6
                paint.update({"text-color": "#111111", "text-halo-color": "#ffffff", "text-halo-width": 1.5})
                tuned_hits += 1

        for pk, pv in list(paint.items()):
            paint[pk] = clean_rgba_str(pv)

        new_layers.append(layer)

    if deferred_station_layer is not None:
        new_layers.append(deferred_station_layer)

    out["layers"] = new_layers
    shift_style_zooms(out, -1)

    if tuned_hits < 5:
        print(
            f"[style-warn] Only {tuned_hits} OpenMapTiles/osm-bright layer IDs matched in '{src_style_path.name}'. "
            "If this style uses another schema (e.g. Protomaps), set config.style.skipBuild=true with an offline-rewritten style.json."
        )

    raw_text = json.dumps(out, ensure_ascii=False)
    if strip_name_ja:
        assert "name:ja" not in raw_text, "Leftover name:ja reference found in style!"
    assert not str(out.get("sprite", "")).startswith(("http://", "https://")), "Remote sprite URL found!"
    assert not str(out.get("glyphs", "")).startswith(("http://", "https://")), "Remote glyphs URL found!"
    for sname, sdef in out.get("sources", {}).items():
        if str(sdef.get("url", "")).startswith(("http://", "https://")):
            raise AssertionError(f"Remote source url in {sname}")
        for turl in sdef.get("tiles", []):
            if str(turl).startswith(("http://", "https://")):
                raise AssertionError(f"Remote tile url in {sname}: {turl}")

    out_style_path.parent.mkdir(parents=True, exist_ok=True)
    out_style_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[style] wrote {out_style_path} ({len(new_layers)} layers, buildings={buildings_mode}, source={source_name})")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Build offline T-Deck Plus MUI MapLibre style from OpenMapTiles style JSON.")
    ap.add_argument("--config", type=pathlib.Path, default=None)
    ap.add_argument("--input", type=pathlib.Path, default=None)
    ap.add_argument("--output", type=pathlib.Path, default=None)
    ap.add_argument("--buildings", choices=("none", "z17"), default=None)
    ap.add_argument("--source-name", default=None)
    ap.add_argument("--vector-maxzoom", type=int, default=None)
    ap.add_argument("--attribution", default=None)
    ap.add_argument("--font-regular", default=None)
    ap.add_argument("--font-bold", default=None)
    ap.add_argument("--roads-minor-minzoom", type=int, default=None)
    ap.add_argument("--name", default=None)
    strip_group = ap.add_mutually_exclusive_group()
    strip_group.add_argument("--strip-name-ja", action="store_true", default=None)
    strip_group.add_argument("--no-strip-name-ja", action="store_false", dest="strip_name_ja")
    args = ap.parse_args()

    cfg, base_dir = load_config(args.config)
    input_cfg = cfg.get("input", {})
    paths_cfg = cfg.get("paths", {})
    style_cfg = cfg.get("style", {})
    attr_cfg = cfg.get("attribution", {})

    src_path = args.input or resolve_path(input_cfg.get("baseStyleJson", "./data/style.json"), base_dir)
    out_path = args.output or resolve_path(paths_cfg.get("generatedStyle", "./assets/style.mui.json"), base_dir)
    if not src_path.exists():
        raise FileNotFoundError(f"Base style JSON not found: {src_path}")

    buildings_mode = args.buildings or style_cfg.get("buildings", "z17")
    source_name = args.source_name or input_cfg.get("sourceName", "openmaptiles")
    vector_maxzoom = int(args.vector_maxzoom if args.vector_maxzoom is not None else input_cfg.get("vectorMaxZoom", 14))
    attribution_override = args.attribution if args.attribution is not None else attr_cfg.get("metadataHtml")
    font_regular = args.font_regular or style_cfg.get("fontRegular", "Noto Sans Regular")
    font_bold = args.font_bold or style_cfg.get("fontBold", "Noto Sans Bold")
    strip_name_ja = bool(args.strip_name_ja if args.strip_name_ja is not None else style_cfg.get("stripNameJa", False))
    roads_minor_minzoom = int(
        args.roads_minor_minzoom if args.roads_minor_minzoom is not None else style_cfg.get("roadsMinorMinZoom", 14)
    )
    style_name = args.name or style_cfg.get("name", "Meshtastic MUI 320x240")

    build_style(
        src_path,
        out_path,
        style_name=style_name,
        buildings_mode=buildings_mode,
        source_name=source_name,
        vector_maxzoom=vector_maxzoom,
        attribution_override=attribution_override,
        font_regular=font_regular,
        font_bold=font_bold,
        strip_name_ja=strip_name_ja,
        roads_minor_minzoom=roads_minor_minzoom,
    )


if __name__ == "__main__":
    main()
