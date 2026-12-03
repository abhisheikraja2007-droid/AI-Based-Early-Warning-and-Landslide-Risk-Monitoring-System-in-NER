from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import geopandas as gpd
import networkx as nx
from pyproj import Transformer


class CorridorRoadGraphRouter:
    def __init__(self, parquet_path: Path = Path("data/inventory/corridor_spatial_features.parquet")) -> None:
        self.parquet_path = Path(parquet_path)
        self._graph: Optional[nx.Graph] = None
        self._nodes_wgs84: Dict[str, Tuple[float, float]] = {}
        self._to_utm = Transformer.from_crs("EPSG:4326", "EPSG:32646", always_xy=True)
        self._to_wgs = Transformer.from_crs("EPSG:32646", "EPSG:4326", always_xy=True)

    def _build_graph(self) -> nx.Graph:
        if self._graph is not None:
            return self._graph

        gdf = gpd.read_parquet(self.parquet_path)
        if gdf.crs is None:
            gdf = gdf.set_crs("EPSG:32646")

        g = nx.Graph()
        corridor_endpoints: Dict[str, List[Tuple[str, float, float]]] = {}

        for _, row in gdf.iterrows():
            sid = str(row["segment_id"])
            cid = str(row.get("corridor_id", "NH37-IMPHAL-JIRIBAM"))
            geom = row.geometry
            coords = list(geom.coords)
            if len(coords) < 2:
                continue
            p0 = (round(float(coords[0][0]), 1), round(float(coords[0][1]), 1))
            p1 = (round(float(coords[-1][0]), 1), round(float(coords[-1][1]), 1))
            u = f"{p0[0]:.1f},{p0[1]:.1f}"
            v = f"{p1[0]:.1f},{p1[1]:.1f}"

            for nid, (x, y) in ((u, p0), (v, p1)):
                if nid not in g:
                    lon, lat = self._to_wgs.transform(x, y)
                    g.add_node(nid, x=x, y=y, lat=float(lat), lon=float(lon))
                    self._nodes_wgs84[nid] = (float(lat), float(lon))

            length_m = float(geom.length) if geom.length > 0 else float(row.get("length_m", 100.0))
            g.add_edge(u, v, segment_id=sid, corridor_id=cid, length_m=length_m)
            corridor_endpoints.setdefault(cid, []).append((u, p0[0], p0[1]))
            corridor_endpoints.setdefault(cid, []).append((v, p1[0], p1[1]))

        # Connect small gaps (<250m) between consecutive corridor endpoints or highway junctions
        all_nodes = list(g.nodes(data=True))
        for i in range(len(all_nodes)):
            u, du = all_nodes[i]
            for j in range(i + 1, len(all_nodes)):
                v, dv = all_nodes[j]
                if g.has_edge(u, v):
                    continue
                dist = math.hypot(du["x"] - dv["x"], du["y"] - dv["y"])
                if dist <= 300.0:
                    g.add_edge(u, v, segment_id=f"CONN-{u[:8]}", corridor_id="JUNCTION", length_m=max(dist, 1.0))

        self._graph = g
        return g

    def _nearest_node(self, lat: float, lon: float) -> Tuple[str, float]:
        g = self._build_graph()
        tx, ty = self._to_utm.transform(lon, lat)
        best_id = ""
        best_dist = float("inf")
        for nid, data in g.nodes(data=True):
            d = math.hypot(data["x"] - tx, data["y"] - ty)
            if d < best_dist:
                best_dist = d
                best_id = nid
        return best_id, best_dist

    def compute_safe_path(
        self,
        origin_lat: float,
        origin_lon: float,
        dest_lat: float,
        dest_lon: float,
        segment_tiers: Dict[str, str],
        avoid_amber: bool = False,
    ) -> Dict[str, Any]:
        g = self._build_graph()
        start_node, start_snap_m = self._nearest_node(origin_lat, origin_lon)
        end_node, end_snap_m = self._nearest_node(dest_lat, dest_lon)

        weighted = nx.Graph()
        for nid, data in g.nodes(data=True):
            weighted.add_node(nid, **data)

        blocked_red = 0
        penalized_amber = 0
        penalized_yellow = 0

        for u, v, edata in g.edges(data=True):
            sid = edata["segment_id"]
            tier = segment_tiers.get(sid, "GREEN")
            if tier == "RED":
                blocked_red += 1
                continue
            if avoid_amber and tier == "AMBER":
                penalized_amber += 1
                continue
            mult = 1.0
            if tier == "AMBER":
                mult = 3.0
                penalized_amber += 1
            elif tier == "YELLOW":
                mult = 1.5
                penalized_yellow += 1
            weighted.add_edge(u, v, weight=edata["length_m"] * mult, **edata)

        try:
            node_path = nx.shortest_path(weighted, source=start_node, target=end_node, weight="weight")
        except nx.NetworkXNoPath:
            return {
                "route_status": "NO_SAFE_ROUTE",
                "reason": "All road-graph paths between origin and destination are blocked by RED/excluded segments.",
                "blocked_red_segments": blocked_red,
                "geometry": None,
                "segment_ids": [],
            }

        coords: List[List[float]] = []
        segment_ids: List[str] = []
        total_length_m = 0.0
        max_tier = "GREEN"
        tier_rank = {"GREEN": 0, "YELLOW": 1, "AMBER": 2, "RED": 3}

        for idx, nid in enumerate(node_path):
            lat, lon = self._nodes_wgs84[nid]
            coords.append([round(lon, 6), round(lat, 6)])
            if idx + 1 < len(node_path):
                edata = weighted[nid][node_path[idx + 1]]
                sid = edata["segment_id"]
                if not sid.startswith("CONN-"):
                    segment_ids.append(sid)
                total_length_m += float(edata["length_m"])
                t = segment_tiers.get(sid, "GREEN")
                if tier_rank.get(t, 0) > tier_rank[max_tier]:
                    max_tier = t

        distance_km = round(total_length_m / 1000.0, 2)
        est_minutes = round((distance_km / 35.0) * 60.0, 1)

        return {
            "route_status": "SAFE_ROUTE_FOUND",
            "routing_engine": "DRISHTI_NETWORKX_ROAD_GRAPH",
            "origin_snap_m": round(start_snap_m, 1),
            "destination_snap_m": round(end_snap_m, 1),
            "distance_km": distance_km,
            "estimated_duration_minutes": est_minutes,
            "max_encountered_tier": max_tier,
            "blocked_red_segments": blocked_red,
            "amber_segments_penalized": penalized_amber,
            "yellow_segments_penalized": penalized_yellow,
            "segment_count": len(segment_ids),
            "segment_ids": segment_ids,
            "geometry": {
                "type": "LineString",
                "coordinates": coords,
            },
        }


road_graph_router = CorridorRoadGraphRouter()
