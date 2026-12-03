from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import geopandas as gpd
from shapely.geometry import box
from shapely.ops import unary_union


@dataclass
class AOIConfig:
    feature_store_path: str = "data/inventory/corridor_spatial_features.parquet"
    buffer_m: float = 3000.0
    tile_size_m: float = 15000.0
    tile_overlap_m: float = 500.0
    analysis_crs: Optional[str] = None


def validate_corridor_geometries(
    gdf: gpd.GeoDataFrame,
    expected_corridors: Sequence[str] = ("NH37-IMPHAL-JIRIBAM", "NH2-KOHIMA-IMPHAL"),
) -> Dict[str, Any]:
    """
    Validate corridor feature store geometries, CRS, uniqueness, and segment lengths.
    Never silently assigns a CRS when CRS metadata is missing.
    """
    if gdf.crs is None:
        raise ValueError("Corridor feature store is missing CRS metadata; refusing to guess EPSG:32646.")
    if gdf.empty:
        raise ValueError("Corridor feature store is empty.")
    if "segment_id" not in gdf.columns or not gdf["segment_id"].is_unique:
        raise ValueError("Corridor feature store must contain unique 'segment_id' values.")
    if gdf.geometry.isnull().any() or gdf.geometry.is_empty.any():
        raise ValueError("Corridor feature store contains null or empty geometries.")
    if not gdf.geometry.is_valid.all():
        raise ValueError("Corridor feature store contains invalid geometries.")

    gdf_wgs84 = gdf.to_crs("EPSG:4326")
    min_lon, min_lat, max_lon, max_lat = gdf_wgs84.total_bounds
    if not (-180.0 <= min_lon <= 180.0 and -180.0 <= max_lon <= 180.0 and -90.0 <= min_lat <= 90.0 and -90.0 <= max_lat <= 90.0):
        raise ValueError(f"Invalid WGS84 coordinates detected: {gdf_wgs84.total_bounds}")

    # Verify UTM Zone 46N suitability (90E - 96E) if using EPSG:32646
    utm46_valid = (min_lon >= 90.0) and (max_lon <= 96.0) and (min_lat >= 0.0)
    corridors_present = sorted(gdf["corridor_id"].astype(str).unique().tolist()) if "corridor_id" in gdf.columns else []
    missing_corridors = [c for c in expected_corridors if c not in corridors_present]

    lengths_m = gdf.geometry.length
    return {
        "segment_count": int(len(gdf)),
        "source_crs": gdf.crs.to_string(),
        "wgs84_bounds": [float(min_lon), float(min_lat), float(max_lon), float(max_lat)],
        "utm46n_justified": bool(utm46_valid),
        "corridors_present": corridors_present,
        "missing_corridors": missing_corridors,
        "segment_length_min_m": float(lengths_m.min()),
        "segment_length_median_m": float(lengths_m.median()),
        "segment_length_max_m": float(lengths_m.max()),
    }


def _normalize_corridor_filter(corridor: str) -> str:
    c = corridor.strip().upper()
    if c in ("NH-37", "NH37", "NH37-IMPHAL-JIRIBAM"):
        return "NH37-IMPHAL-JIRIBAM"
    if c in ("NH-2", "NH2", "NH2-KOHIMA-IMPHAL"):
        return "NH2-KOHIMA-IMPHAL"
    return corridor


def build_corridor_aois(
    parquet_path: str | Path = "data/inventory/corridor_spatial_features.parquet",
    corridors: Optional[Sequence[str]] = None,
    buffer_m: float = 3000.0,
    tile_size_m: float = 15000.0,
    tile_overlap_m: float = 500.0,
    analysis_crs: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Build independent buffered corridor AOIs and deterministic overlapping download tiles.
    """
    path = Path(parquet_path)
    if not path.exists():
        raise FileNotFoundError(f"Corridor feature store not found: {path}")

    gdf = gpd.read_parquet(path)
    validation = validate_corridor_geometries(gdf)
    source_crs = gdf.crs.to_string()

    if analysis_crs is None:
        if validation["utm46n_justified"]:
            target_crs = "EPSG:32646"
        else:
            w = validation["wgs84_bounds"]
            lon_c = 0.5 * (w[0] + w[2])
            zone = int(math.floor((lon_c + 180.0) / 6.0)) + 1
            target_crs = f"EPSG:{32600 + zone}"
    else:
        target_crs = analysis_crs

    gdf_proj = gdf.to_crs(target_crs) if source_crs != target_crs else gdf
    selected_ids = (
        [_normalize_corridor_filter(c) for c in corridors]
        if corridors
        else validation["corridors_present"]
    )

    aois: Dict[str, Dict[str, Any]] = {}
    for cid in selected_ids:
        sub = gdf_proj[gdf_proj["corridor_id"] == cid]
        if sub.empty:
            continue
        buffered_geom = unary_union(sub.geometry.buffer(buffer_m))
        aoi_gdf_m = gpd.GeoDataFrame([{"corridor_id": cid, "geometry": buffered_geom}], crs=target_crs)
        aoi_gdf_wgs = aoi_gdf_m.to_crs("EPSG:4326")

        minx, miny, maxx, maxy = buffered_geom.bounds
        step = max(tile_size_m - tile_overlap_m, 1000.0)
        nx = max(1, int(math.ceil((maxx - minx) / step)))
        ny = max(1, int(math.ceil((maxy - miny) / step)))

        tiles: List[Dict[str, Any]] = []
        for ix in range(nx):
            for iy in range(ny):
                tx0 = minx + ix * step
                ty0 = miny + iy * step
                tx1 = min(maxx, tx0 + tile_size_m)
                ty1 = min(maxy, ty0 + tile_size_m)
                tile_box = box(tx0, ty0, tx1, ty1)
                if not buffered_geom.intersects(tile_box):
                    continue
                tile_wgs = gpd.GeoSeries([tile_box], crs=target_crs).to_crs("EPSG:4326").iloc[0]
                tiles.append(
                    {
                        "tile_id": f"{cid}_T{ix:02d}_{iy:02d}",
                        "corridor_id": cid,
                        "bounds_metric": [float(tx0), float(ty0), float(tx1), float(ty1)],
                        "bounds_wgs84": [float(v) for v in tile_wgs.bounds],
                        "geometry_metric": tile_box,
                        "geometry_wgs84": tile_wgs,
                    }
                )

        aois[cid] = {
            "corridor_id": cid,
            "short_name": "NH37" if "NH37" in cid else ("NH2" if "NH2" in cid else cid),
            "segment_count": int(len(sub)),
            "buffer_m": float(buffer_m),
            "source_crs": source_crs,
            "analysis_crs": target_crs,
            "reprojected": source_crs != target_crs,
            "area_km2": float(buffered_geom.area / 1e6),
            "bounds_metric": [float(v) for v in buffered_geom.bounds],
            "bounds_wgs84": [float(v) for v in aoi_gdf_wgs.total_bounds],
            "geometry_metric": buffered_geom,
            "geometry_wgs84": aoi_gdf_wgs.geometry.iloc[0],
            "tiles": tiles,
        }

    return {
        "validation": validation,
        "analysis_crs": target_crs,
        "aois": aois,
    }
