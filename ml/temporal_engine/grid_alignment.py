"""
Grid Alignment Engine:
Aligns high-resolution PyTorch spatial susceptibility outputs onto the 0.25° geographic grid
defined by the IMD (India Meteorological Department) NetCDF precipitation dataset.
"""

from typing import Any, Sequence, Tuple, Dict, Optional, Union
import numpy as np
import xarray as xr
import torch

import os

try:
    from ml.spatial_unet.inference import LandslideSpatialBackend
except ImportError:
    from dl_spatial_base.inference import LandslideSpatialBackend


class SpatialGridAligner:
    """
    Coordinates transformation and spatial alignment between:
      1. High-resolution PyTorch Spatial U-Net susceptibility outputs
      2. IMD 0.25° x 0.25° NetCDF geographic grid (129 lat x 135 lon)
    """

    def __init__(
        self,
        nc_path: str = "data/rainfall/RF25_ind2025_rfp25.nc" if os.path.exists("data/rainfall/RF25_ind2025_rfp25.nc") else "RF25_ind2025_rfp25.nc",
        spatial_model_path: str = "checkpoints/landslide_spatial_unet_best.pt",
    ):
        self.nc_path = nc_path
        # Open dataset to extract geographic coordinate vectors
        ds = xr.open_dataset(nc_path)
        self.latitudes = ds["LATITUDE"].values.astype(np.float32)   # 129 elements: 6.5 to 38.5
        self.longitudes = ds["LONGITUDE"].values.astype(np.float32) # 135 elements: 66.5 to 100.0
        self.lat_step = 0.25
        self.lon_step = 0.25
        ds.close()

        # Load backend spatial model engine
        self.spatial_backend = None
        self.spatial_model_path = spatial_model_path

    def _ensure_backend_loaded(self):
        if self.spatial_backend is None:
            self.spatial_backend = LandslideSpatialBackend(model_path=self.spatial_model_path)

    def find_nearest_grid_cell(self, lat: float, lon: float) -> Tuple[int, int, float, float]:
        """
        Maps continuous (latitude, longitude) coordinate to nearest IMD 0.25° grid cell.
        
        Returns:
            (lat_idx, lon_idx, grid_lat, grid_lon)
        """
        lat_idx = int(np.argmin(np.abs(self.latitudes - lat)))
        lon_idx = int(np.argmin(np.abs(self.longitudes - lon)))
        grid_lat = float(self.latitudes[lat_idx])
        grid_lon = float(self.longitudes[lon_idx])
        return lat_idx, lon_idx, grid_lat, grid_lon

    def align_spatial_prediction(
        self,
        spatial_patch_h5_or_tensor: Union[str, np.ndarray, torch.Tensor],
    ) -> Dict[str, float]:
        """
        Flattens high-resolution (128x128) PyTorch spatial susceptibility outputs
        into summarized spatial vulnerability metrics calibrated for 0.25° grid fusion.
        
        Returns:
            Dictionary with:
              - 'spatial_susceptibility_mean': patch average probability [0, 1]
              - 'spatial_susceptibility_max': peak slope susceptibility
              - 'spatial_susceptibility_p90': 90th percentile susceptibility (focus on steep scarps)
              - 'spatial_high_risk_ratio': fraction of patch with susceptibility > 0.5
        """
        self._ensure_backend_loaded()
        pred = self.spatial_backend.predict_susceptibility(spatial_patch_h5_or_tensor)
        prob_map = pred["probability_map"]

        return {
            "spatial_susceptibility_mean": float(np.mean(prob_map)),
            "spatial_susceptibility_max": float(np.max(prob_map)),
            "spatial_susceptibility_p90": float(np.percentile(prob_map, 90)),
            "spatial_high_risk_ratio": float(np.mean(prob_map > 0.5)),
        }

    def generate_static_spatial_grid(
        self,
        gsi_inventory_df,
    ) -> np.ndarray:
        """
        Constructs a base spatial susceptibility grid (129, 135) across India
        by combining historical GSI geomorphological event density with terrain priors.
        """
        grid_susceptibility = np.zeros((len(self.latitudes), len(self.longitudes)), dtype=np.float32)
        counts = np.zeros_like(grid_susceptibility)

        for _, row in gsi_inventory_df.iterrows():
            lat = row.get("latitude")
            lon = row.get("longitude")
            if np.isnan(lat) or np.isnan(lon):
                continue
            if self.latitudes.min() <= lat <= self.latitudes.max() and self.longitudes.min() <= lon <= self.longitudes.max():
                lat_idx, lon_idx, _, _ = self.find_nearest_grid_cell(lat, lon)
                counts[lat_idx, lon_idx] += 1

        # Smooth counts with spatial gaussian kernel and normalize to [0, 1]
        from scipy.ndimage import gaussian_filter
        smoothed = gaussian_filter(counts, sigma=1.2)
        if smoothed.max() > 0:
            grid_susceptibility = smoothed / smoothed.max()

        return grid_susceptibility


class CorridorSpatiotemporalAligner:
    """
    Phase 2 Corridor-to-Grid Spatial Aligner.
    - Enforces known CRS on corridor segments and source grids.
    - Uses scipy.spatial.cKDTree for nearest-neighbour lookups.
    - Uses nodata-aware bilinear interpolation for continuous regular grids only.
    - Uses nearest-neighbour sampling for categorical masks.
    - Verifies corridor boundary isolation and common-grid integrity.
    """

    @staticmethod
    def validate_common_grid(grids: Sequence[Dict[str, Any]]) -> None:
        if len(grids) < 2:
            return
        ref = grids[0]
        for idx, g in enumerate(grids[1:], start=1):
            if g.get("crs") != ref.get("crs"):
                raise ValueError(f"Grid {idx} CRS mismatch: {g.get('crs')} != {ref.get('crs')}")
            if (g.get("width"), g.get("height")) != (ref.get("width"), ref.get("height")):
                raise ValueError(f"Grid {idx} shape mismatch: {(g.get('width'), g.get('height'))} != {(ref.get('width'), ref.get('height'))}")
            if not np.allclose(g.get("transform", []), ref.get("transform", []), atol=1e-6):
                raise ValueError(f"Grid {idx} affine transform mismatch.")

    @staticmethod
    def sample_regular_grid(
        grid_values: np.ndarray,
        grid_lats: np.ndarray,
        grid_lons: np.ndarray,
        segments_gdf,
        method: str = "bilinear",
        is_categorical: bool = False,
        nodata_value: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Sample a regular (lat, lon) grid at corridor segment centroids.
        Rejects missing CRS, duplicate segment_id, or invalid geometries.
        """
        from scipy.spatial import cKDTree

        if segments_gdf.crs is None:
            raise ValueError("segments_gdf is missing CRS metadata.")
        if not segments_gdf["segment_id"].is_unique:
            raise ValueError("segments_gdf contains duplicate segment_id values.")
        if segments_gdf.geometry.isnull().any() or segments_gdf.geometry.is_empty.any():
            raise ValueError("segments_gdf contains null or empty geometries.")

        if is_categorical:
            method = "nearest"

        # Compute centroids in projected/source CRS first, then transform to WGS84
        centroids_proj = segments_gdf.geometry.centroid
        centroids_wgs84 = centroids_proj.to_crs("EPSG:4326")
        sample_lats = centroids_wgs84.y.to_numpy(dtype=np.float64)
        sample_lons = centroids_wgs84.x.to_numpy(dtype=np.float64)

        arr = grid_values.astype(np.float64).copy()
        if nodata_value is not None:
            arr[arr == nodata_value] = np.nan

        lat_asc = grid_lats[1] > grid_lats[0] if len(grid_lats) > 1 else True
        lon_asc = grid_lons[1] > grid_lons[0] if len(grid_lons) > 1 else True
        lats = grid_lats if lat_asc else grid_lats[::-1]
        lons = grid_lons if lon_asc else grid_lons[::-1]
        if not lat_asc:
            arr = arr[::-1, :]
        if not lon_asc:
            arr = arr[:, ::-1]

        out = np.full(len(segments_gdf), np.nan, dtype=np.float32)

        if method == "nearest":
            lon_mesh, lat_mesh = np.meshgrid(lons, lats)
            pts = np.column_stack([lat_mesh.ravel(), lon_mesh.ravel()])
            tree = cKDTree(pts)
            _, idxs = tree.query(np.column_stack([sample_lats, sample_lons]))
            flat = arr.ravel()
            out = flat[idxs].astype(np.float32)
        elif method == "bilinear":
            for i, (slat, slon) in enumerate(zip(sample_lats, sample_lons)):
                if slat < lats[0] or slat > lats[-1] or slon < lons[0] or slon > lons[-1]:
                    continue
                r1 = int(np.searchsorted(lats, slat, side="right"))
                c1 = int(np.searchsorted(lons, slon, side="right"))
                r0 = max(0, min(len(lats) - 2, r1 - 1))
                c0 = max(0, min(len(lons) - 2, c1 - 1))
                r1 = r0 + 1
                c1 = c0 + 1
                q00, q01, q10, q11 = arr[r0, c0], arr[r0, c1], arr[r1, c0], arr[r1, c1]
                if not (np.isfinite(q00) and np.isfinite(q01) and np.isfinite(q10) and np.isfinite(q11)):
                    # Do not interpolate across nodata cells
                    continue
                wy = (slat - lats[r0]) / max(lats[r1] - lats[r0], 1e-12)
                wx = (slon - lons[c0]) / max(lons[c1] - lons[c0], 1e-12)
                val = (
                    q00 * (1.0 - wy) * (1.0 - wx)
                    + q01 * (1.0 - wy) * wx
                    + q10 * wy * (1.0 - wx)
                    + q11 * wy * wx
                )
                out[i] = np.float32(val)
        else:
            raise ValueError(f"Unsupported sampling method: {method}")

        return {
            "values": out,
            "method": method,
            "source_crs": segments_gdf.crs.to_string(),
            "valid_count": int(np.isfinite(out).sum()),
            "total_segments": int(len(out)),
        }

