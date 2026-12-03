"""
Convenience CLI launcher for Landslide4Sense Spatial Base Training & Phase 1 COG/Feature-Store Export.
Run:
    python ml/train_spatial_baseline.py --epochs 10 --batch_size 32 --loss combined
    python ml/train_spatial_baseline.py --export-cog --build-feature-store --dem path/to/dem.tif
"""

import json
import os
import random
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

import numpy as np
import rasterio
import torch
from rasterio.transform import Affine

# Add workspace and module directory to sys.path
current_dir = os.path.dirname(os.path.abspath(__file__))
root_dir = os.path.abspath(os.path.join(current_dir, ".."))
if current_dir not in sys.path:
    sys.path.insert(0, current_dir)
if root_dir not in sys.path:
    sys.path.insert(0, root_dir)

try:
    from ml.spatial_unet.train import train, argparse
    from ml.spatial_unet.dataset import PHASE1_SPATIAL_CHANNELS
except ImportError:
    from spatial_unet.train import train, argparse
    from spatial_unet.dataset import PHASE1_SPATIAL_CHANNELS


def set_deterministic_seed(seed: int = 42) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def export_spatial_baseline_cog(
    susceptibility_score: np.ndarray,
    transform: Affine,
    crs: str,
    output_path: str | Path = "checkpoints/spatial_baseline_cog.tif",
    nodata_value: float = -9999.0,
    metadata: Optional[Dict[str, Any]] = None,
    calibrated: bool = False,
) -> Dict[str, Any]:
    """
    Export Float32 spatial susceptibility score (or calibrated probability if calibrated=True)
    as a validated Cloud-Optimized GeoTIFF (COG) via temporary GeoTIFF -> rio-cogeo.
    """
    from rio_cogeo.cogeo import cog_translate, cog_validate
    from rio_cogeo.profiles import cog_profiles

    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    arr = susceptibility_score.astype(np.float32)
    valid = np.isfinite(arr) & (arr != np.float32(nodata_value))
    arr = np.where(valid, np.clip(arr, 0.0, 1.0), np.float32(nodata_value))

    score_label = "calibrated_landslide_probability" if calibrated else "uncalibrated_susceptibility_score"
    tags = {
        "MODEL_NAME": "DRISHTI-NER SpatialUNet",
        "MODEL_VERSION": "phase1_v1.0.0",
        "SCORE_SEMANTICS": score_label,
        "EXPORT_TIMESTAMP_UTC": datetime.now(timezone.utc).isoformat(),
        "NODATA_VALUE": str(nodata_value),
        "FEATURE_CHANNELS": json.dumps(list(PHASE1_SPATIAL_CHANNELS)),
    }
    if metadata:
        for k, v in metadata.items():
            tags[str(k).upper()] = v if isinstance(v, str) else json.dumps(v)

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_tif = Path(tmpdir) / "temp_baseline.tif"
        with rasterio.open(
            tmp_tif,
            "w",
            driver="GTiff",
            height=arr.shape[0],
            width=arr.shape[1],
            count=1,
            dtype="float32",
            crs=crs,
            transform=transform,
            nodata=nodata_value,
        ) as dst:
            dst.write(arr, 1)
            dst.set_band_description(1, score_label)
            dst.update_tags(**tags)

        profile = cog_profiles.get("deflate")
        profile.update({"blockxsize": 256, "blockysize": 256})
        cog_translate(
            str(tmp_tif),
            str(out_path),
            profile,
            overview_level=4,
            overview_resampling="average",
            quiet=True,
        )

    is_valid, errors, warnings = cog_validate(str(out_path), strict=True, quiet=True)
    with rasterio.open(out_path) as src:
        band = src.read(1)
        ok = np.isfinite(band) & (band != np.float32(nodata_value))
        report = {
            "cog_path": str(out_path),
            "cog_valid": bool(is_valid),
            "cog_errors": list(errors),
            "cog_warnings": list(warnings),
            "crs": str(src.crs),
            "bounds": list(src.bounds),
            "shape": [src.height, src.width],
            "resolution": list(src.res),
            "valid_percentage": round(float(ok.mean() * 100.0), 2),
            "min_score": float(band[ok].min()) if np.any(ok) else None,
            "max_score": float(band[ok].max()) if np.any(ok) else None,
            "nan_inf_count": int(np.sum(~np.isfinite(band))),
            "score_semantics": score_label,
        }
    return report


def run_phase1_spatial_export(
    dem_path: Optional[str | Path] = None,
    cog_output: str | Path = "checkpoints/spatial_baseline_cog.tif",
    parquet_output: str | Path = "data/inventory/corridor_spatial_features.parquet",
    corridors: Sequence[str] = ("NH-37", "NH-2"),
    dry_run: bool = False,
) -> Dict[str, Any]:
    """
    Generate Phase 1 spatial baseline COG and corridor spatial feature store when
    a georeferenced DEM is available, or produce a corridor feature store with
    explicit missing-DEM/SAR/optical flags.
    """
    from ml.spatial_unet.dem_conditioning import (
        DEMConditioningConfig,
        condition_dem,
        compute_terrain_derivatives,
        extract_upslope_wedges,
        generate_d8_pointer,
        preprocess_dem,
        segment_road_corridor,
    )
    from ml.spatial_unet.geospatial_features import build_corridor_feature_store

    if dem_path is not None and Path(dem_path).exists():
        if dry_run:
            return {"status": "DRY_RUN_READY", "dem_path": str(dem_path)}
        cfg = DEMConditioningConfig()
        prep = preprocess_dem(dem_path, nodata_value=cfg.nodata_value)
        cond = condition_dem(prep["elevation_m"], prep["valid_dem_mask"], prep["transform"], prep["crs"], cfg)
        derivs = compute_terrain_derivatives(cond["conditioned_dem"], prep["valid_dem_mask"], prep["transform"], prep["crs"], cfg)
        d8_ptr, _ = generate_d8_pointer(cond["conditioned_dem"], prep["valid_dem_mask"], prep["transform"], prep["crs"], cfg)

        # Heuristic terrain susceptibility baseline [0, 1] when full 14-band georeferenced stack is absent
        slope_norm = np.clip(derivs["slope_deg"] / 45.0, 0.0, 1.0)
        twi_norm = np.clip((derivs["twi"] - 2.0) / 10.0, 0.0, 1.0)
        score = np.where(
            derivs["valid_dem_mask"].astype(bool),
            0.65 * slope_norm + 0.35 * twi_norm,
            cfg.nodata_value,
        ).astype(np.float32)

        cog_report = export_spatial_baseline_cog(
            susceptibility_score=score,
            transform=prep["transform"],
            crs=prep["crs"],
            output_path=cog_output,
            nodata_value=cfg.nodata_value,
            metadata={"source_dem": str(dem_path)},
            calibrated=False,
        )
        segments_gdf = segment_road_corridor(corridors=corridors, target_crs=prep["crs"], segment_length_m=cfg.segment_length_m)
        upslope_records, _ = extract_upslope_wedges(segments_gdf, d8_ptr, derivs, prep["transform"], cfg)
        gdf = build_corridor_feature_store(
            segments_gdf=segments_gdf,
            upslope_records=upslope_records,
            output_path=parquet_output,
            transform=prep["transform"],
            source_manifest={"dem_path": str(dem_path), "sar": "missing", "optical": "missing"},
        )
        return {"status": "COMPLETED", "cog_report": cog_report, "parquet_segments": len(gdf)}

    # No georeferenced DEM on disk -> segment corridors accurately & record missingness explicitly
    segments_gdf = segment_road_corridor(corridors=corridors, segment_length_m=100.0)
    empty_upslope = [
        {
            "segment_id": sid,
            "upslope_pixel_count": 0,
            "upslope_area_m2": 0.0,
            "valid_upslope_fraction": 0.0,
            "upslope_slope_p90": float("nan"),
            "upslope_slope_mean": float("nan"),
            "upslope_twi_p90": float("nan"),
            "upslope_curv_min": float("nan"),
            "upslope_bare_soil_max": float("nan"),
            "upslope_elevation_range_m": float("nan"),
            "upslope_tri_mean": float("nan"),
            "upslope_spi_p90": float("nan"),
            "band1_slope_p90": float("nan"),
            "band2_slope_p90": float("nan"),
            "band3_slope_p90": float("nan"),
            "band1_twi_p90": float("nan"),
            "band2_twi_p90": float("nan"),
            "band3_twi_p90": float("nan"),
        }
        for sid in segments_gdf["segment_id"]
    ]
    if dry_run:
        return {
            "status": "DRY_RUN_MISSING_DEM",
            "corridors": list(corridors),
            "segment_count": len(segments_gdf),
            "missing_inputs": ["georeferenced_dem_geotiff", "sentinel1_grd", "sentinel2_l2a"],
        }

    gdf = build_corridor_feature_store(
        segments_gdf=segments_gdf,
        upslope_records=empty_upslope,
        output_path=parquet_output,
        source_manifest={
            "dem": "missing_standalone_geotiff",
            "sentinel1_sar": "missing",
            "sentinel2_optical": "missing",
            "note": "Corridor geometry segmented at 100m; raster features await georeferenced DEM/SAR/S2 ingestion.",
        },
    )
    return {
        "status": "PARTIAL_NO_GEOREFERENCED_RASTERS",
        "parquet_path": str(parquet_output),
        "parquet_segments": len(gdf),
        "cog_status": "BLOCKED_MISSING_GEOREFERENCED_DEM",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Landslide4Sense Deep Learning Spatial Susceptibility Baseline")
    default_data_dir = os.path.join(root_dir, "data", "satellite_patches") if os.path.exists(os.path.join(root_dir, "data", "satellite_patches")) else "data/satellite_patches"
    parser.add_argument("--data_dir", type=str, default=default_data_dir, help="Dataset directory containing TrainData and ValidData")
    parser.add_argument("--output_dir", type=str, default="checkpoints", help="Directory where .pt models will be saved")
    parser.add_argument("--epochs", type=int, default=10, help="Number of training epochs")
    parser.add_argument("--batch_size", type=int, default=32, help="Batch size (e.g. 16, 32, 64)")
    parser.add_argument("--lr", type=float, default=1e-3, help="Initial learning rate")
    parser.add_argument("--loss", type=str, default="combined", choices=["combined", "focal", "dice"], help="Loss function")
    parser.add_argument("--focal_alpha", type=float, default=0.75, help="Alpha parameter for Focal Loss")
    parser.add_argument("--focal_gamma", type=float, default=2.0, help="Gamma focusing parameter for Focal Loss")
    parser.add_argument("--num_workers", type=int, default=2, help="Number of DataLoader worker processes")
    parser.add_argument("--normalize", type=str, default="zscore", choices=["zscore", "minmax"], help="Per-band normalization method")
    parser.add_argument("--max_batches", type=int, default=None, help="Optional max batches per epoch for quick smoke-testing")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic random seed")
    parser.add_argument("--export-cog", action="store_true", help="Run Phase 1 COG export")
    parser.add_argument("--build-feature-store", action="store_true", help="Build corridor_spatial_features.parquet")
    parser.add_argument("--dem", type=str, default=None, help="Optional georeferenced DEM GeoTIFF path")
    parser.add_argument("--dry-run", action="store_true", help="Dry run Phase 1 spatial export")

    args = parser.parse_args()
    set_deterministic_seed(args.seed)

    if args.export_cog or args.build_feature_store:
        res = run_phase1_spatial_export(
            dem_path=args.dem,
            cog_output=os.path.join(args.output_dir, "spatial_baseline_cog.tif"),
            parquet_output=os.path.join(root_dir, "data", "inventory", "corridor_spatial_features.parquet"),
            dry_run=args.dry_run,
        )
        print(json.dumps(res, indent=2))
        sys.exit(0)

    print("=" * 80)
    print("LANDSLIDE4SENSE DEEP LEARNING SPATIAL BASELINE")
    print("=" * 80)
    print(f"Data Directory:     {os.path.abspath(args.data_dir)}")
    print(f"Output Directory:   {os.path.abspath(args.output_dir)}")
    print(f"Loss Function:      {args.loss.upper()} (Alpha: {args.focal_alpha}, Gamma: {args.focal_gamma})")
    print(f"Batch Size:         {args.batch_size} | Epochs: {args.epochs}")
    print(f"Normalization:      {args.normalize.upper()} (Strict per-band Sentinel-2 + ALOS DEM)")
    if args.max_batches is not None:
        print(f"Max Batches/Epoch:  {args.max_batches}")
    print("=" * 80)

    results = train(
        data_dir=args.data_dir,
        output_dir=args.output_dir,
        epochs=args.epochs,
        batch_size=args.batch_size,
        lr=args.lr,
        loss_type=args.loss,
        focal_alpha=args.focal_alpha,
        focal_gamma=args.focal_gamma,
        num_workers=args.num_workers,
        normalize_method=args.normalize,
        max_batches=args.max_batches,
    )

    print("\nSummary of Training:")
    print(f"Best Epoch: {results['best_epoch']} | Best Val F1 (Dice): {results['best_val_f1']:.4f}")
    print(f"Model checkpoint: {results['model_path']}")
    print(f"Spatial embedding weights: {results['embedding_path']}")
