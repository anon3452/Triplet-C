"""
YOLOv8 fire and smoke detection -> the emergency engine's `vision_fire_smoke` event -> its decision.

Runs the trained fire/smoke model (runs/detect/train/weights/best.pt) on an image, turns the detections into
the same event the mock camera sends (mocks/mock_fire.json), and gives it to the EmergencyAgent on mocks.
The Triplet C Twin has no cameras: this is the emergency engine's perception path, demonstrated on mocks.

    .venv\\Scripts\\python Emergency-Agent\\detect_fire.py                 (first sample test image)
    .venv\\Scripts\\python Emergency-Agent\\detect_fire.py path\\to\\image.jpg --camera CAM-F4-02

Needs: ultralytics (CPU torch is enough). Run from brain/axes/emergency/engine.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
YOLO_DIR = HERE / "Fire-Smoke-detection" / "YOLOv8-Fire-and-Smoke-Detection"
WEIGHTS = YOLO_DIR / "runs" / "detect" / "train" / "weights" / "best.pt"
SAMPLES = YOLO_DIR / "datasets" / "fire-8" / "test" / "images"
ENGINE = HERE.parent
sys.path.insert(0, str(ENGINE / "src"))


def detect(image: Path, conf: float = 0.25) -> dict:
    from ultralytics import YOLO
    model = YOLO(str(WEIGHTS))
    res = model.predict(str(image), conf=conf, verbose=False)[0]
    names = res.names
    h, w = res.orig_shape
    best = {"fire": 0.0, "smoke": 0.0}
    fire_area = 0.0
    for box in res.boxes:
        label = str(names[int(box.cls)]).lower()
        c = float(box.conf)
        x1, y1, x2, y2 = (float(v) for v in box.xyxy[0])
        for k in best:
            if k in label:
                best[k] = max(best[k], c)
                if k == "fire":
                    fire_area += (x2 - x1) * (y2 - y1) / (w * h) * 100
    return {"fire_conf": best["fire"], "smoke_conf": best["smoke"], "flame_area_pct": round(min(fire_area, 100.0), 1),
            "boxes": len(res.boxes)}


def to_event(d: dict, camera: str, block: str, lat: float, lon: float) -> dict:
    """The same shape as mocks/mock_fire.json, so the engine cannot tell the camera from the mock."""
    return {"id": f"evt-yolo-{camera.lower()}", "source": "cv_camera_edge", "kind": "vision_fire_smoke",
            "lat": lat, "lon": lon,
            "data": {"camera_id": camera, "block_id": block, "fire_detected": d["fire_conf"] >= 0.5,
                     "smoke_detected": d["smoke_conf"] >= 0.5,
                     "confidence": round(max(d["fire_conf"], d["smoke_conf"]), 2),
                     "flame_area_pct": d["flame_area_pct"]}}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("image", nargs="?", help="image file (default: the first sample test image)")
    ap.add_argument("--camera", default="CAM-F4-02")
    ap.add_argument("--block", default="F4")
    ap.add_argument("--lat", type=float, default=36.801)
    ap.add_argument("--lon", type=float, default=10.184)
    a = ap.parse_args()
    image = Path(a.image) if a.image else sorted(SAMPLES.glob("*.jpg"))[0]
    d = detect(image)
    ev = to_event(d, a.camera, a.block, a.lat, a.lon)
    print(f"image   {image.name}")
    print(f"YOLO    fire {d['fire_conf']:.2f}  smoke {d['smoke_conf']:.2f}  flame area {d['flame_area_pct']}%  ({d['boxes']} boxes)")
    print("event   " + json.dumps(ev))
    from modules.emergency_agent import EmergencyAgent
    r = EmergencyAgent().process_event(ev)
    print(f"brain   severity {r['severity']}: " + ", ".join(
        a["type"] + (f" {a['units']}" if a.get("units") else "") for a in r["actions"]) or "no action")
    return 0


if __name__ == "__main__":
    sys.exit(main())
