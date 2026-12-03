import json
import subprocess
import sys


def test_phase4_fresh_subprocess_rss_and_latency():
    """
    Measure actual process RSS and per-component inference latencies in a clean
    subprocess (without pytest/torch loaded).
    """
    code = """
import json, os, time, psutil
from datetime import datetime, timezone
p = psutil.Process(os.getpid())
rss_start = p.memory_info().rss / (1024*1024)
from backend.model_cache import model_cache
from backend.corridors import evaluate_segment_phase4
model_cache.load_models(load_legacy_unet=False)
rss_post_load = p.memory_info().rss / (1024*1024)
segs = list(model_cache.segment_lookup.keys())[:20]
lats = []
for i, sid in enumerate(segs):
    res = evaluate_segment_phase4(
        segment_id=sid,
        window_id=f"BENCH_{i}_{time.time_ns()}",
        rain_24h=42.0,
        api_7d=60.0,
        weather_status="WEATHER_VALID",
    )
    lats.append(res)
rss_peak = p.memory_info().rss / (1024*1024)
print(json.dumps({
    "rss_start_mb": round(rss_start, 2),
    "rss_post_load_mb": round(rss_post_load, 2),
    "rss_peak_mb": round(rss_peak, 2),
    "mean_model_ms": round(sum(x["model_inference_latency_ms"] for x in lats)/len(lats), 3),
    "mean_shap_ms": round(sum(x["shap_latency_ms"] for x in lats)/len(lats), 3),
    "mean_total_ms": round(sum(x["inference_latency_ms"] for x in lats)/len(lats), 3),
}))
"""
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    metrics = json.loads(proc.stdout.strip().splitlines()[-1])
    assert metrics["rss_post_load_mb"] > 0.0
    assert metrics["mean_model_ms"] < 50.0
