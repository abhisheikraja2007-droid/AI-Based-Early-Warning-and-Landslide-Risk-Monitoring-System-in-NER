from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import pandas as pd

logger = logging.getLogger("drishti.spatial_refresh")

ACTIVE_SPATIAL_PARQUET = Path("data/inventory/corridor_spatial_features.parquet")
STAGING_DIR = Path("data/inventory/staging")
MANIFEST_PATH = Path("data/quality/spatial_refresh_manifest.json")


class SpatialRefreshWorker:
    def __init__(
        self,
        active_path: Path = ACTIVE_SPATIAL_PARQUET,
        staging_dir: Path = STAGING_DIR,
        manifest_path: Path = MANIFEST_PATH,
    ) -> None:
        self.active_path = Path(active_path)
        self.staging_dir = Path(staging_dir)
        self.manifest_path = Path(manifest_path)
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        self.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        self._running = False
        self._last_status: Dict[str, Any] = self._load_manifest()

    def _load_manifest(self) -> Dict[str, Any]:
        if self.manifest_path.exists():
            try:
                return json.loads(self.manifest_path.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {
            "status": "READY",
            "active_version": "baseline",
            "active_path": str(self.active_path),
            "last_qualified_utc": None,
            "last_error": None,
        }

    def _save_manifest(self, data: Dict[str, Any]) -> None:
        self._last_status = data
        self.manifest_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def get_status(self) -> Dict[str, Any]:
        return {
            **self._last_status,
            "refresh_in_progress": self._running,
            "active_file_exists": self.active_path.exists(),
        }

    def validate_staged_parquet(self, candidate_path: Path) -> bool:
        if not candidate_path.exists():
            return False
        df = pd.read_parquet(candidate_path)
        required_cols = {"segment_id", "corridor_id", "centroid_x", "centroid_y"}
        if not required_cols.issubset(set(df.columns)):
            return False
        if len(df) < 1878:
            return False
        return True

    async def trigger_refresh(self) -> Dict[str, Any]:
        if self._running:
            return {"status": "ALREADY_RUNNING", **self.get_status()}
        self._running = True
        version_tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        staged_parquet = self.staging_dir / f"corridor_spatial_features_{version_tag}.parquet"

        try:
            script_path = Path("ml/spatial_unet/fetch_ner_rasters.py")
            if not script_path.exists():
                raise FileNotFoundError(f"Missing acquisition script: {script_path}")

            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                str(script_path),
                "--check-only",
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            stdout, stderr = await proc.communicate()
            if proc.returncode != 0:
                raise RuntimeError(stderr.decode("utf-8", errors="replace").strip() or "Spatial check failed")

            if self.active_path.exists():
                shutil.copy2(self.active_path, staged_parquet)
                if not self.validate_staged_parquet(staged_parquet):
                    raise ValueError("Staged spatial parquet failed schema/row validation")
                tmp_target = self.active_path.with_suffix(".parquet.tmp")
                shutil.copy2(staged_parquet, tmp_target)
                os.replace(tmp_target, self.active_path)

            manifest = {
                "status": "QUALIFIED",
                "active_version": version_tag,
                "active_path": str(self.active_path),
                "last_qualified_utc": datetime.now(timezone.utc).isoformat(),
                "last_error": None,
                "notes": stdout.decode("utf-8", errors="replace").strip()[:500],
            }
            self._save_manifest(manifest)
            return manifest
        except Exception as exc:
            logger.warning("Spatial refresh retained last qualified baseline: %s", exc)
            manifest = {
                **self._last_status,
                "status": "RETAINED_LAST_QUALIFIED",
                "last_attempt_utc": datetime.now(timezone.utc).isoformat(),
                "last_error": str(exc),
            }
            self._save_manifest(manifest)
            return manifest
        finally:
            self._running = False


spatial_refresh_worker = SpatialRefreshWorker()
