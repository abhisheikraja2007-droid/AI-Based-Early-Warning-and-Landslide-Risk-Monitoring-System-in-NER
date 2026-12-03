from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import geopandas as gpd
import numpy as np
from shapely.strtree import STRtree


@dataclass
class SpatialSplit:
    split_id: str
    strategy: str
    val_corridor: Optional[str]
    train_sample_ids: List[str]
    val_sample_ids: List[str]
    excluded_sample_ids: List[str]
    buffer_m: float
    min_measured_distance_m: Optional[float]
    train_pos: int
    train_neg: int
    val_pos: int
    val_neg: int
    status: str  # "VALID" or "BLOCKED_INSUFFICIENT_SPATIAL_SUPPORT"
    reason: Optional[str] = None


def verify_min_distance_m(
    train_geoms: Sequence[Any],
    val_geoms: Sequence[Any],
    required_min_m: float = 2000.0,
    tol_m: float = 1e-3,
) -> Tuple[Optional[float], bool]:
    """
    Independently compute the minimum Euclidean distance (m) between all retained
    training geometries and all validation geometries using Shapely STRtree.
    """
    if not train_geoms or not val_geoms:
        return None, True
    val_tree = STRtree(list(val_geoms))
    min_d = float("inf")
    for tg in train_geoms:
        nearest_idx = val_tree.nearest(tg)
        d = float(tg.distance(val_geoms[nearest_idx]))
        if d < min_d:
            min_d = d
    return min_d, min_d >= (required_min_m - tol_m)


def _validate_split_gdf(gdf: gpd.GeoDataFrame) -> None:
    if gdf.crs is None:
        raise ValueError("Spatial CV requires a known metric CRS; received crs=None.")
    if not gdf.crs.is_projected:
        raise ValueError(f"Spatial CV requires a projected metric CRS, got {gdf.crs.to_string()}.")
    if gdf.geometry.isnull().any() or gdf.geometry.is_empty.any():
        raise ValueError("Spatial CV received null or empty geometries.")
    if not gdf.geometry.is_valid.all():
        raise ValueError("Spatial CV received invalid geometries.")


def _apply_exclusion_and_build_split(
    gdf: gpd.GeoDataFrame,
    val_mask: np.ndarray,
    split_id: str,
    strategy: str,
    val_corridor: Optional[str],
    buffer_m: float,
    target_col: str = "target_label",
    event_group_col: str = "event_group_id",
    min_train_pos: int = 2,
    min_val_pos: int = 1,
) -> SpatialSplit:
    val_df = gdf[val_mask]
    cand_train_df = gdf[~val_mask]

    # Enforce event-group integrity: exclude any candidate train row sharing an event group with val
    if event_group_col in gdf.columns:
        val_groups = set(val_df[event_group_col].dropna().astype(str).tolist())
    else:
        val_groups = set()

    val_geoms = list(val_df.geometry)
    val_tree = STRtree(val_geoms) if val_geoms else None

    kept_indices = []
    excluded_ids: List[str] = []
    for idx, row in cand_train_df.iterrows():
        sid = str(row["sample_id"])
        if event_group_col in row and str(row[event_group_col]) in val_groups:
            excluded_ids.append(sid)
            continue
        if val_tree is not None and buffer_m > 0.0:
            nearest_idx = val_tree.nearest(row.geometry)
            dist = float(row.geometry.distance(val_geoms[nearest_idx]))
            if dist < buffer_m - 1e-6:
                excluded_ids.append(sid)
                continue
        kept_indices.append(idx)

    train_df = cand_train_df.loc[kept_indices]
    min_d, dist_ok = verify_min_distance_m(list(train_df.geometry), val_geoms, required_min_m=buffer_m)
    if not dist_ok:
        raise AssertionError(f"Spatial exclusion violated in {split_id}: min_d={min_d:.2f}m < {buffer_m}m")

    t_pos = int((train_df[target_col] == 1).sum()) if not train_df.empty else 0
    t_neg = int((train_df[target_col] == 0).sum()) if not train_df.empty else 0
    v_pos = int((val_df[target_col] == 1).sum()) if not val_df.empty else 0
    v_neg = int((val_df[target_col] == 0).sum()) if not val_df.empty else 0

    status = "VALID"
    reason = None
    if t_pos < min_train_pos or v_pos < min_val_pos or t_neg == 0 or v_neg == 0:
        status = "BLOCKED_INSUFFICIENT_SPATIAL_SUPPORT"
        reason = f"Insufficient class support (train={t_pos}+/{t_neg}-, val={v_pos}+/{v_neg}-)"

    return SpatialSplit(
        split_id=split_id,
        strategy=strategy,
        val_corridor=val_corridor,
        train_sample_ids=train_df["sample_id"].astype(str).tolist(),
        val_sample_ids=val_df["sample_id"].astype(str).tolist(),
        excluded_sample_ids=excluded_ids,
        buffer_m=float(buffer_m),
        min_measured_distance_m=round(float(min_d), 3) if min_d is not None else None,
        train_pos=t_pos,
        train_neg=t_neg,
        val_pos=v_pos,
        val_neg=v_neg,
        status=status,
        reason=reason,
    )


def leave_one_corridor_out_splits(
    gdf: gpd.GeoDataFrame,
    buffer_m: float = 2000.0,
    target_col: str = "target_label",
) -> Dict[str, Any]:
    """
    Strategy A: Leave-One-Corridor-Out spatial CV.
    Note: With only two corridors (NH-37, NH-2), this yields 2 geographic holdouts and
    does not establish broad generalization across all of Northeast India.
    """
    _validate_split_gdf(gdf)
    corridors = sorted(gdf["corridor_id"].astype(str).unique().tolist())
    splits: List[SpatialSplit] = []
    for cid in corridors:
        val_mask = (gdf["corridor_id"].astype(str) == cid).to_numpy()
        sp = _apply_exclusion_and_build_split(
            gdf=gdf,
            val_mask=val_mask,
            split_id=f"LOCO_{cid}",
            strategy="leave_one_corridor_out",
            val_corridor=cid,
            buffer_m=buffer_m,
            target_col=target_col,
        )
        splits.append(sp)

    return {
        "strategy": "leave_one_corridor_out",
        "corridor_count": len(corridors),
        "generalization_limitation": "Only 2 corridors available; insufficient to prove region-wide NER generalization.",
        "splits": splits,
    }


def chainage_blocked_splits(
    gdf: gpd.GeoDataFrame,
    n_blocks: int = 5,
    buffer_m: float = 2000.0,
    target_col: str = "target_label",
) -> Dict[str, Any]:
    """
    Strategy B: Contiguous chainage-blocked spatial CV with metric exclusion buffer.
    """
    _validate_split_gdf(gdf)
    work = gdf.copy()
    work["_sort_key"] = work["corridor_id"].astype(str) + "_" + work["chainage_start_m"].fillna(0.0).map(lambda x: f"{x:012.2f}")
    ordered_idx = work.sort_values("_sort_key").index.to_numpy()
    blocks = np.array_split(ordered_idx, max(2, n_blocks))

    splits: List[SpatialSplit] = []
    for b_idx, val_idx in enumerate(blocks):
        val_mask = work.index.isin(val_idx)
        sp = _apply_exclusion_and_build_split(
            gdf=work,
            val_mask=val_mask,
            split_id=f"CHAINAGE_BLOCK_{b_idx}",
            strategy="chainage_blocked",
            val_corridor=None,
            buffer_m=buffer_m,
            target_col=target_col,
        )
        splits.append(sp)

    return {
        "strategy": "chainage_blocked",
        "n_blocks": len(blocks),
        "buffer_m": float(buffer_m),
        "splits": splits,
    }


def save_split_manifest(
    splits: Sequence[SpatialSplit],
    output_path: str | Path = "checkpoints/temporal_engine_split_manifest.json",
    random_seed: int = 42,
) -> Path:
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "phase3_split_v1.0.0",
        "random_seed": random_seed,
        "split_count": len(splits),
        "splits": [asdict(s) for s in splits],
    }
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return out_path
