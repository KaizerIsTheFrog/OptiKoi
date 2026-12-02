"""OptiKoi pipeline: segmentation model (variety + mask) + pose model (keypoints).

Keypoint order (must match your Roboflow skeleton):
    0 snout, 1 head_end, 2 midpoint, 3 tail_base, 4 tail_tip

Proportion settings (target ratio, tolerance, quality limits) are read from the
`proportion:` section of grader_config.yaml.

Batch evaluation (ground truth = name of the image's parent folder):
    python pipeline.py --seg ../models/seg_best.pt --pose ../models/key_best.pt \
        --images ../dataset/Test --out ../outputs/uat.csv --save-overlays ../outputs/overlays
"""
import argparse
import csv
import re
from pathlib import Path

import cv2
import numpy as np
import yaml
from ultralytics import YOLO

IGNORE_CLASSES = {"fish"}      # generic classes that are not a variety
SNOUT, HEAD_END, MID, TAIL_BASE, TAIL_TIP = range(5)
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}

# Used only for keys missing from the yaml `proportion:` section.
PROPORTION_DEFAULTS = {
    "ratio_range": [4.0, 5.0],      # whole length (snout -> tail base) / head length
    "tolerance": 1.5,               # score falls to 0 this far outside ratio_range
    "plausible_range": [2.5, 8.0],  # outside this the keypoints are almost certainly wrong
    "kpt_conf_min": 0.5,            # every keypoint must be at least this confident
    "straight_min": 0.90,           # snout->tail_base distance / path length along the body
}


def load_proportion_cfg(config_path):
    """Read the `proportion:` section of grader_config.yaml, filling in defaults."""
    with open(config_path, encoding="utf-8") as fh:
        section = (yaml.safe_load(fh) or {}).get("proportion", {}) or {}
    return {**PROPORTION_DEFAULTS, **section}


def _norm(name):
    """'Hi Utsuri' / 'hi_utsuri' / 'HiUtsuri' -> 'hiutsuri'."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _d(a, b):
    return float(np.linalg.norm(np.asarray(a, float) - np.asarray(b, float)))


def measure(kpts):
    """kpts: (5, 2) array. Head : whole length to the tail base, e.g. 1:4 -> ratio 4.
    Whole length = path snout -> head_end -> midpoint -> tail_base (tail fin excluded).
    Returns ratio (whole length / head length), straightness, head, body."""
    path = [kpts[SNOUT], kpts[HEAD_END], kpts[MID], kpts[TAIL_BASE]]
    body = sum(_d(path[i], path[i + 1]) for i in range(len(path) - 1))
    head = _d(kpts[SNOUT], kpts[HEAD_END])
    if head < 1e-6 or body < 1e-6:
        return None, None, head, body
    return body / head, _d(kpts[SNOUT], kpts[TAIL_BASE]) / body, head, body


def proportion_score(ratio, lo, hi, tolerance):
    """1.0 inside [lo, hi], linearly down to 0 at `tolerance` outside it."""
    if ratio is None:
        return None
    dist = max(lo - ratio, ratio - hi, 0.0)
    return float(max(0.0, 1.0 - dist / tolerance))


class OptiKoi:
    def __init__(self, seg_weights, pose_weights, proportion_cfg, conf=0.25):
        """proportion_cfg: the `proportion:` section of grader_config.yaml
        (see load_proportion_cfg)."""
        self.seg = YOLO(seg_weights)
        self.pose = YOLO(pose_weights)
        self.conf = conf
        self.prop = {**PROPORTION_DEFAULTS, **proportion_cfg}

    def analyze(self, img):
        out = {"variety": None, "variety_conf": 0.0, "ratio": None, "straightness": None,
               "proportion_score": None, "quality_ok": False, "issues": [],
               "mask": None, "kpts": None}

        # --- variety + mask (take the most confident instance) ---
        s = self.seg.predict(img, imgsz=640, conf=self.conf, verbose=False)[0]
        cand = [] if s.boxes is None else [
            k for k in range(len(s.boxes))
            if _norm(s.names[int(s.boxes.cls[k])]) not in IGNORE_CLASSES]
        if not cand:
            out["issues"].append("no variety detected (seg)")
        else:
            i = max(cand, key=lambda k: float(s.boxes.conf[k]))
            out["variety"] = s.names[int(s.boxes.cls[i])]
            out["variety_conf"] = float(s.boxes.conf[i])
            if s.masks is not None:
                m = np.zeros(img.shape[:2], np.uint8)
                cv2.fillPoly(m, [s.masks.xy[i].astype(np.int32)], 1)
                out["mask"] = m

        # --- keypoints + proportions ---
        p = self.pose.predict(img, imgsz=640, conf=self.conf, verbose=False)[0]
        if p.keypoints is None or len(p.boxes) == 0:
            out["issues"].append("no keypoints")
            return out
        j = int(p.boxes.conf.argmax())
        kxy = p.keypoints.xy[j].cpu().numpy()
        kcf = (p.keypoints.conf[j].cpu().numpy() if p.keypoints.conf is not None
               else np.ones(len(kxy)))
        out["kpts"] = kxy
        if len(kxy) != 5:
            out["issues"].append(f"expected 5 keypoints, got {len(kxy)}")
            return out

        P = self.prop
        ratio, straight, _, _ = measure(kxy)
        out.update(ratio=ratio, straightness=straight,
                   proportion_score=proportion_score(ratio, *P["ratio_range"], P["tolerance"]))
        if kcf.min() < P["kpt_conf_min"]:
            out["issues"].append("low keypoint confidence")
        if straight is not None and straight < P["straight_min"]:
            out["issues"].append("fish bent / not straight")
        lo, hi = P["plausible_range"]
        if ratio is not None and not (lo <= ratio <= hi):
            out["issues"].append("implausible ratio (check keypoint order)")
        out["quality_ok"] = not out["issues"]
        return out


def draw_overlay(img, r):
    vis = img.copy()
    if r["mask"] is not None:
        cnts, _ = cv2.findContours(r["mask"], cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cv2.drawContours(vis, cnts, -1, (255, 200, 0), 2)
    if r["kpts"] is not None:
        for k, pt in enumerate(r["kpts"]):
            cv2.circle(vis, tuple(int(v) for v in pt), 7, (0, 0, 255), -1)
            cv2.putText(vis, str(k), tuple(int(v) + 8 for v in pt),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
    ratio = "n/a" if r["ratio"] is None else f"{r['ratio']:.2f}"
    text = f"{r['variety']} {r['variety_conf']:.2f} | ratio {ratio}"
    cv2.putText(vis, text, (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 0), 2)
    if r["issues"]:
        cv2.putText(vis, "; ".join(r["issues"]), (10, 62),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 165, 255), 2)
    return vis


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seg", required=True)
    ap.add_argument("--pose", required=True)
    ap.add_argument("--images", required=True)
    ap.add_argument("--out", default="outputs/uat.csv")
    ap.add_argument("--save-overlays", default=None)
    ap.add_argument("--config", default=str(Path(__file__).with_name("grader_config.yaml")))
    a = ap.parse_args()

    koi = OptiKoi(a.seg, a.pose, load_proportion_cfg(a.config))
    known = {_norm(n): n for n in koi.seg.names.values() if _norm(n) not in IGNORE_CLASSES}
    files = sorted(p for p in Path(a.images).rglob("*") if p.suffix.lower() in IMAGE_EXTS)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    if a.save_overlays:
        Path(a.save_overlays).mkdir(parents=True, exist_ok=True)

    rows, correct, labelled = [], 0, 0
    for f in files:
        img = cv2.imread(str(f))
        r = koi.analyze(img)
        truth = known.get(_norm(f.parent.name))
        hit = None
        if truth:
            labelled += 1
            hit = r["variety"] == truth
            correct += bool(hit)
        rows.append({"file": f.name, "truth_variety": truth, "pred_variety": r["variety"],
                     "variety_conf": round(r["variety_conf"], 3), "correct": hit,
                     "ratio": None if r["ratio"] is None else round(r["ratio"], 3),
                     "straightness": None if r["straightness"] is None else round(r["straightness"], 3),
                     "proportion_score": None if r["proportion_score"] is None else round(r["proportion_score"], 3),
                     "quality_ok": r["quality_ok"], "issues": "; ".join(r["issues"])})
        if a.save_overlays:
            cv2.imwrite(str(Path(a.save_overlays) / f.name), draw_overlay(img, r))

    with open(a.out, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    print(f"{len(rows)} images -> {a.out}")
    if labelled:
        print(f"variety accuracy: {correct}/{labelled} = {100 * correct / labelled:.1f}%")
    print(f"quality flags: {sum(not r['quality_ok'] for r in rows)} images")


if __name__ == "__main__":
    main()