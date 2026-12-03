from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.transform import Affine, from_origin
from rasterio.warp import reproject

logger = logging.getLogger(__name__)


def build_reference_grid(
    bounds_metric: Tuple[float, float, float, float],
    resolution_m: float = 30.0,
    crs: str = "EPSG:32646",
) -> Dict[str, Any]:
    minx, miny, maxx, maxy = bounds_metric
    width = max(1, int(np.ceil((maxx - minx) / resolution_m)))
    height = max(1, int(np.ceil((maxy - miny) / resolution_m)))
    transform = from_origin(minx, maxy, resolution_m, resolution_m)
    return {
        "crs": crs,
        "resolution_m": float(resolution_m),
        "width": width,
        "height": height,
        "transform": transform,
        "bounds": [minx, maxy - height * resolution_m, minx + width * resolution_m, maxy],
    }


def align_raster_to_reference_grid(
    src_path: str | Path,
    dst_path: str | Path,
    reference_grid: Dict[str, Any],
    is_categorical: bool = False,
    nodata_value: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Reproject and align a raster onto the exact reference grid using bilinear resampling
    for continuous data and nearest-neighbor for categorical/mask data.
    """
    src_path = Path(src_path)
    dst_path = Path(dst_path)
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    resampling = Resampling.nearest if is_categorical else Resampling.bilinear

    with rasterio.open(src_path) as src:
        if src.crs is None:
            raise ValueError(f"Source raster {src_path} has no CRS.")
        dst_dtype = src.dtypes[0]
        dst_nodata = nodata_value if nodata_value is not None else src.nodata
        if dst_nodata is None:
            dst_nodata = 0 if is_categorical else -9999.0

        dst_arr = np.full(
            (src.count, reference_grid["height"], reference_grid["width"]),
            dst_nodata,
            dtype=dst_dtype,
        )
        for b in range(1, src.count + 1):
            reproject(
                source=rasterio.band(src, b),
                destination=dst_arr[b - 1],
                src_transform=src.transform,
                src_crs=src.crs,
                src_nodata=src.nodata,
                dst_transform=reference_grid["transform"],
                dst_crs=reference_grid["crs"],
                dst_nodata=dst_nodata,
                resampling=resampling,
            )

        with rasterio.open(
            dst_path,
            "w",
            driver="GTiff",
            height=reference_grid["height"],
            width=reference_grid["width"],
            count=src.count,
            dtype=dst_dtype,
            crs=reference_grid["crs"],
            transform=reference_grid["transform"],
            nodata=dst_nodata,
            tiled=True,
            compress="deflate",
        ) as dst:
            dst.write(dst_arr)
            for b in range(1, src.count + 1):
                if src.descriptions[b - 1]:
                    dst.set_band_description(b, src.descriptions[b - 1])
            dst.update_tags(
                RESAMPLING_METHOD="nearest" if is_categorical else "bilinear",
                SOURCE_RESOLUTION=str(src.res),
            )

    return validate_raster(dst_path)


def validate_raster(
    raster_path: str | Path,
    expected_crs: Optional[str] = None,
    expected_range: Optional[Tuple[float, float]] = None,
    min_valid_pct: float = 0.0,
) -> Dict[str, Any]:
    """
    Independent raster quality & spatial metadata validator.
    """
    path = Path(raster_path)
    if not path.exists() or path.stat().st_size == 0:
        return {"path": str(path), "valid": False, "error": "file_missing_or_empty"}

    try:
        with rasterio.open(path) as src:
            crs_str = src.crs.to_string() if src.crs else None
            if crs_str is None:
                return {"path": str(path), "valid": False, "error": "missing_crs"}
            if expected_crs and crs_str != expected_crs:
                return {"path": str(path), "valid": False, "error": f"crs_mismatch:{crs_str}!={expected_crs}"}

            band_reports: List[Dict[str, Any]] = []
            overall_valid = True
            for b in range(1, src.count + 1):
                arr = src.read(b)
                nodata = src.nodata
                is_float = np.issubdtype(arr.dtype, np.floating)
                nan_cnt = int(np.isnan(arr).sum()) if is_float else 0
                inf_cnt = int(np.isinf(arr).sum()) if is_float else 0

                valid_mask = np.ones(arr.shape, dtype=bool)
                if is_float:
                    valid_mask &= np.isfinite(arr)
                if nodata is not None:
                    valid_mask &= arr != nodata

                valid_pct = float(valid_mask.mean() * 100.0)
                if valid_pct < min_valid_pct or valid_pct == 0.0:
                    overall_valid = False

                vals = arr[valid_mask]
                vmin = float(vals.min()) if vals.size else None
                vmax = float(vals.max()) if vals.size else None
                if expected_range and vals.size:
                    if vmin < expected_range[0] or vmax > expected_range[1]:
                        overall_valid = False

                band_reports.append(
                    {
                        "band": b,
                        "description": src.descriptions[b - 1],
                        "dtype": str(arr.dtype),
                        "valid_pct": round(valid_pct, 2),
                        "nan_count": nan_cnt,
                        "inf_count": inf_cnt,
                        "min": vmin,
                        "max": vmax,
                    }
                )

            return {
                "path": str(path),
                "valid": overall_valid,
                "size_bytes": path.stat().st_size,
                "crs": crs_str,
                "transform": list(src.transform)[:6],
                "bounds": list(src.bounds),
                "resolution": list(src.res),
                "width": src.width,
                "height": src.height,
                "count": src.count,
                "nodata": src.nodata,
                "bands": band_reports,
            }
    except Exception as exc:
        return {"path": str(path), "valid": False, "error": str(exc)}


def ingest_gsi_faults(
    faults_path: str | Path = "data/inventory/gsi_faults.geojson",
    target_crs: str = "EPSG:32646",
    default_mapping_scale: str = "1:250000",
) -> Dict[str, Any]:
    """
    Validate and ingest authorized GSI Bhukosh fault/thrust vector layers
    (GeoJSON, Shapefile, or GeoPackage) without fabricating missing faults.
    """
    path = Path(faults_path)
    if not path.exists():
        return {
            "status": "BLOCKED_MISSING_GSI_FAULTS",
            "path": str(path),
            "gdf": None,
            "metadata": {
                "source": "GSI Bhukosh (authorized user export required)",
                "feature_count": 0,
                "mapping_scale": None,
                "crs": None,
            },
        }

    gdf = gpd.read_file(path)
    if gdf.crs is None:
        raise ValueError(f"GSI fault file {path} has no CRS.")
    gdf = gdf[gdf.geometry.notnull() & (~gdf.geometry.is_empty)].copy()
    gdf = gdf[gdf.geometry.is_valid].copy()
    gdf = gdf.drop_duplicates(subset=["geometry"]).reset_index(drop=True)
    gdf_proj = gdf.to_crs(target_crs) if gdf.crs.to_string() != target_crs else gdf

    scale = str(gdf["mapping_scale"].iloc[0]) if "mapping_scale" in gdf.columns and not gdf.empty else default_mapping_scale
    return {
        "status": "COMPLETED",
        "path": str(path),
        "gdf": gdf_proj,
        "metadata": {
            "source": str(path),
            "source_crs": gdf.crs.to_string(),
            "analysis_crs": target_crs,
            "feature_count": int(len(gdf_proj)),
            "geometry_types": gdf_proj.geometry.geom_type.value_counts().to_dict(),
            "mapping_scale": scale,
            "positional_uncertainty_note": f"Coarse geological lineaments ({scale}); do not interpret as metre-precise fault traces.",
        },
    }
