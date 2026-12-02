"""OptiKoi grader: image + mask + keypoints -> colour features -> gates + weighted score -> A / B / Cull.

All rules, numbers and their sources live in grader_config.yaml. This file only contains the engine.

Print the rule table for your supervisor (no models needed):
    python grader.py --config grader_config.yaml --rules-md outputs/grading_rules.md

Batch run (uses pipeline.py for variety / mask / keypoints):
    python grader.py --seg ../models/seg_best.pt --pose ../models/key_best.pt \
        --images ../dataset/Test --config grader_config.yaml --out ../outputs/grades.csv \
        [--truth expert_grades.csv] [--save-debug ../outputs/debug]
expert_grades.csv needs the columns: file,grade   (A / B / Cull)
"""
import argparse
import csv
import re
from collections import Counter
from pathlib import Path

import cv2
import numpy as np
import yaml

NB = 20  # slices along the body used to normalise the sideways position
OPS = {"<": lambda a, b: a < b, "<=": lambda a, b: a <= b,
       ">": lambda a, b: a > b, ">=": lambda a, b: a >= b}
COLOURS = ("red", "white", "black", "blue")
KEYS = ("cov", "head_cov", "trunk_cov", "t_off", "lat_off", "small_blobs", "edge", "span", "tail_cov")
QUALITY = {"red": "depth", "white": "purity", "black": "depth"}   # extra colour-quality feature per colour
BASES = {"source", "adapted", "design"}
OVERLAY_BGR = {"red": (0, 0, 255), "white": (255, 255, 0), "black": (255, 0, 255), "blue": (255, 128, 0)}


def _norm(name):
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def known_features():
    names = {f"{c}_{k}" for c in COLOURS for k in KEYS}
    names |= {f"{c}_{k}" for c, k in QUALITY.items()}
    return names


# --------------------------------------------------------------------- config
def validate_config(cfg):
    """Catch typos before a demo: unknown features, bad weights, unknown sources."""
    feats, sources, problems = known_features(), set(cfg["sources"]), []

    def check_source(rule, label):
        ids = [s.strip() for s in str(rule.get("source", "")).split(",")]
        for s in ids:
            if s not in sources and s != "design":
                problems.append(f"{label}: unknown source '{s}'")
        if rule.get("basis") not in BASES:
            problems.append(f"{label}: basis must be one of {sorted(BASES)}")

    for variety, rules in cfg["varieties"].items():
        if rules is None:
            continue
        for g in rules.get("gates", []):
            label = f"{variety}/{g.get('id')}"
            check_source(g, label)
            for c in g["all"]:
                if c["feature"] not in feats:
                    problems.append(f"{label}: unknown feature '{c['feature']}'")
                if c["op"] not in OPS:
                    problems.append(f"{label}: unknown operator '{c['op']}'")
        total = 0.0
        for s in rules["scores"]:
            label = f"{variety}/{s.get('id')}"
            check_source(s, label)
            if s["feature"] not in feats:
                problems.append(f"{label}: unknown feature '{s['feature']}'")
            if len(s["shape"]) != 4:
                problems.append(f"{label}: shape needs 4 numbers")
            total += s["weight"]
        if abs(total - 1.0) > 1e-6:
            problems.append(f"{variety}: score weights add up to {total:.3f}, not 1.0")
    for key in {f.split("_", 1)[1] for f in feats}:
        if key not in cfg["feature_help"]:
            problems.append(f"feature_help is missing '{key}'")
    if problems:
        raise ValueError("grader_config.yaml problems:\n  " + "\n  ".join(problems))


def load_config(path):
    with open(path, encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    cfg["varieties"] = {_norm(k): v for k, v in cfg["varieties"].items()}
    validate_config(cfg)
    return cfg


def trapezoid(x, a, b, c, d):
    """0 below a, ramps to 1 at b, 1 until c, ramps to 0 at d (use +-inf for open ends)."""
    if x < a or x > d:
        return 0.0
    if x < b:
        return (x - a) / (b - a) if b > a else 1.0
    if x <= c:
        return 1.0
    return (d - x) / (d - c) if d > c else 1.0


# ------------------------------------------------------------------ geometry
class Geometry:
    """Body coordinate system from the keypoints: t = 0 at snout, 1 at tail base;
    sideways position s is normalised to -1..1 using the body width at that t."""

    def __init__(self, img_shape, mask, kpts):
        snout, head_end, tail_base = (np.asarray(kpts[i], float) for i in (0, 1, 3))
        axis = tail_base - snout
        self.L = float(np.linalg.norm(axis))
        if self.L < 10:
            raise ValueError("body axis too short")
        self.u = axis / self.L
        self.v = np.array([-self.u[1], self.u[0]])
        self.snout = snout
        self.t_head = float((head_end - snout) @ self.u / self.L)

        ys, xs = np.nonzero(mask)
        t, s = self._ts(xs, ys)
        keep = (t >= 0) & (t <= 1)          # body only: snout .. tail base (no tail fin)
        xs, ys, t, s = xs[keep], ys[keep], t[keep], s[keep]
        if len(t) == 0:
            raise ValueError("empty body region")
        idx = np.clip((t * NB).astype(int), 0, NB - 1)
        smin, smax = np.full(NB, np.inf), np.full(NB, -np.inf)
        np.minimum.at(smin, idx, s)
        np.maximum.at(smax, idx, s)
        self.centre = (smin + smax) / 2
        self.half = np.maximum((smax - smin) / 2, 1e-6)
        self.body_t = t
        self.body2d = np.zeros(img_shape[:2], np.uint8)
        self.body2d[ys, xs] = 1

    def _ts(self, xs, ys):
        p = np.column_stack([xs, ys]).astype(float) - self.snout
        return p @ self.u / self.L, p @ self.v

    def project(self, xs, ys):
        t, s = self._ts(xs, ys)
        idx = np.clip((t * NB).astype(int), 0, NB - 1)
        return t, (s - self.centre[idx]) / self.half[idx]


# ------------------------------------------------------------------- colours
def colour_masks(hsv, body2d, c):
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    raw = {
        "red": ((H <= c["red"]["h_low"]) | (H >= c["red"]["h_high"]))
               & (S >= c["red"]["s_min"]) & (V >= c["red"]["v_min"]),
        "white": (S <= c["white"]["s_max"]) & (V >= c["white"]["v_min"]),
        "black": V <= c["black"]["v_max"],
        "blue": (H >= c["blue"]["h_min"]) & (H <= c["blue"]["h_max"])
                & (S >= c["blue"]["s_min"]) & (V >= c["blue"]["v_min"]),
    }
    k3 = np.ones((3, 3), np.uint8)
    out = {}
    for name, m in raw.items():
        m = (m & body2d.astype(bool)).astype(np.uint8)
        out[name] = cv2.morphologyEx(m, cv2.MORPH_OPEN, k3)  # remove speckle
    return out


def compute_features(img, mask, kpts, cfg):
    g = Geometry(img.shape, mask, kpts)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    masks = colour_masks(hsv, g.body2d, cfg["colours"])
    n_body = len(g.body_t)
    tail_start = cfg.get("tail_start", 0.85)
    head_area = max(int((g.body_t <= g.t_head).sum()), 1)
    trunk_area = max(int((g.body_t > g.t_head).sum()), 1)
    tail_area = max(int((g.body_t >= tail_start).sum()), 1)

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    grad = cv2.magnitude(cv2.Sobel(gray, cv2.CV_32F, 1, 0), cv2.Sobel(gray, cv2.CV_32F, 0, 1)) / 1020.0
    inner = cv2.erode(g.body2d, np.ones((7, 7), np.uint8))  # keep the fish outline out of the edge measure

    f = {}
    for name, m in masks.items():
        ys, xs = np.nonzero(m)
        f[f"{name}_cov"] = len(xs) / n_body
        if len(xs) == 0:
            for k in KEYS[1:]:
                f[f"{name}_{k}"] = 0.0
            if name in QUALITY:
                f[f"{name}_{QUALITY[name]}"] = 0.0
            continue
        t, s = g.project(xs, ys)
        f[f"{name}_t_off"] = abs(float(t.mean()) - 0.5)
        f[f"{name}_lat_off"] = abs(float(s.mean()))
        f[f"{name}_head_cov"] = float((t <= g.t_head).sum()) / head_area
        f[f"{name}_trunk_cov"] = float((t > g.t_head).sum()) / trunk_area
        f[f"{name}_tail_cov"] = float((t >= tail_start).sum()) / tail_area
        f[f"{name}_span"] = float(np.percentile(s, 90) - np.percentile(s, 10))
        _, _, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
        areas = stats[1:, cv2.CC_STAT_AREA]
        f[f"{name}_small_blobs"] = int(((areas >= cfg["min_blob_px"])
                                        & (areas < cfg["small_blob_frac"] * n_body)).sum())
        boundary = (m - cv2.erode(m, np.ones((3, 3), np.uint8))) * inner
        f[f"{name}_edge"] = float(grad[boundary > 0].mean()) if boundary.any() else 0.0
        if name == "red":
            f["red_depth"] = float(hsv[ys, xs, 1].mean()) / 255.0
        elif name == "white":
            f["white_purity"] = float(np.clip(1 - hsv[ys, xs, 1].mean() / cfg["colours"]["white"]["s_max"], 0, 1))
        elif name == "black":
            f["black_depth"] = float(np.clip(1 - hsv[ys, xs, 2].mean() / cfg["colours"]["black"]["v_max"], 0, 1))
    return f, masks


# -------------------------------------------------------------------- grading
def grade(img, mask, kpts, variety, proportion_score, cfg):
    rules = cfg["varieties"].get(_norm(variety))
    if rules is None:
        return {"grade": None, "status": f"no rules defined for '{variety}'", "gates": [], "features": {}}
    if mask is None or kpts is None or proportion_score is None:
        return {"grade": None, "status": "missing mask / keypoints", "gates": [], "features": {}}
    try:
        f, masks = compute_features(img, mask, kpts, cfg)
    except ValueError as e:
        return {"grade": None, "status": str(e), "gates": [], "features": {}}

    gates = [f"[{gt['id']}] {gt['reason']} (source {gt['source']})"
             for gt in rules.get("gates", [])
             if all(OPS[c["op"]](f[c["feature"]], c["value"]) for c in gt["all"])]

    components = {}
    for sc in rules["scores"]:
        v = f[sc["feature"]]
        components[sc["id"]] = {"feature": sc["feature"], "value": v, "weight": sc["weight"],
                                "score": trapezoid(v, *sc["shape"]), "source": sc["source"]}
    pattern = (sum(c["score"] * c["weight"] for c in components.values())
               / sum(c["weight"] for c in components.values()))
    w = cfg["weights"]
    total = w["pattern"] * pattern + w["proportion"] * proportion_score

    if gates:
        letter = "Cull"
    elif total >= cfg["grades"]["A"]:
        letter = "A"
    elif total >= cfg["grades"]["B"]:
        letter = "B"
    else:
        letter = "Cull"
    return {"grade": letter, "status": "ok", "total": total, "pattern_score": pattern,
            "proportion_score": proportion_score, "gates": gates,
            "components": components, "features": f, "masks": masks}


def evaluate(koi, img, cfg, variety=None):
    """Full pipeline for one image (used by the CLI and the web UI).
    koi: pipeline.OptiKoi. variety: optional manual override; the fish is then graded with
    that variety's rules instead of the detected one. Returns (analysis, grade_result_or_None, grade_label)."""
    r = koi.analyze(img)
    use_variety = variety or r["variety"]
    if use_variety is None or r["mask"] is None or not r["quality_ok"]:
        return r, None, "RECAPTURE"
    res = grade(img, r["mask"], r["kpts"], use_variety, r["proportion_score"], cfg)
    return r, res, res["grade"] or "NO_RULES"


def colour_overlay(img, res):
    vis = img.copy()
    for name, m in res["masks"].items():
        vis[m > 0] = (0.5 * vis[m > 0] + 0.5 * np.array(OVERLAY_BGR[name])).astype(np.uint8)
    text = f"{res['grade']}  total {res['total']:.2f}  pattern {res['pattern_score']:.2f}"
    cv2.putText(vis, text, (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 0), 2)
    if res["gates"]:
        cv2.putText(vis, res["gates"][0], (10, 62), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 165, 255), 2)
    return vis


# ------------------------------------------------------------- rule table (for the supervisor)
def _feature_text(feature, cfg):
    colour, key = feature.split("_", 1)
    return f"{colour}: {cfg['feature_help'][key]}"


def _describe_shape(shape):
    a, b, c, d = shape
    inf = float("inf")
    if a == -inf and b == -inf:
        return f"full score up to {c:g}, falling to 0 at {d:g}"
    if c == inf and d == inf:
        return f"0 at {a:g}, full score from {b:g}"
    return f"full score from {b:g} to {c:g}; 0 below {a:g} or above {d:g}"


def _cell(text):
    return str(text).replace("|", "/").replace("\n", " ")


def rules_markdown(cfg):
    names = {"kohaku": "Kohaku", "sanke": "Sanke", "showa": "Showa", "asagi": "Asagi",
             "hiutsuri": "Hi Utsuri", "shiroutsuri": "Shiro Utsuri"}
    L = ["# OptiKoi grading rules", "",
         "Generated from `grader_config.yaml`. Every rule lists its source. The sources give rules in words; "
         "**all numbers are starting values chosen by the project team** and are calibrated on camera images.", "",
         "**Basis:** `source` = the source states the rule directly; `adapted` = the source states it in words and "
         "we chose how to measure it; `design` = our own decision.", "",
         "## Sources", "", "| ID | Title | Author | Date | Caveat |", "|---|---|---|---|---|"]
    for sid, s in cfg["sources"].items():
        L.append(f"| {sid} | [{_cell(s['title'])}]({s['url']}) | {_cell(s['author'])} | {s['date']} | {_cell(s['caveat'])} |")

    w, gr, p = cfg["weights"], cfg["grades"], cfg["proportion"]
    L += ["", "## How the grade is decided", "",
          f"- Total = {w['pattern']:g} x pattern score + {w['proportion']:g} x proportion score.",
          f"- Any triggered cull rule gives **Cull**. Otherwise total >= {gr['A']:g} is **A**, "
          f">= {gr['B']:g} is **B**, below that is **Cull**.",
          f"- Weights: {cfg['weights_note']}",
          f"- Proportion (source {p['source']}, basis {p['basis']}): {p['note']}", ""]

    for key, label in names.items():
        rules = cfg["varieties"].get(key)
        L += [f"## {label}", ""]
        if rules is None:
            L += ["No rules defined yet.", ""]
            continue
        gates = rules.get("gates", [])
        if gates:
            L += ["**Cull rules (any one triggers Cull)**", "",
                  "| ID | Rule | Condition | Source and reference | Basis | Why |", "|---|---|---|---|---|---|"]
            for g in gates:
                cond = " AND ".join(f"{_feature_text(c['feature'], cfg)} {c['op']} {c['value']:g}" for c in g["all"])
                L.append(f"| {g['id']} | {_cell(g['reason'])} | {_cell(cond)} | {g['source']}: {_cell(g['ref'])} | "
                         f"{g['basis']} | {_cell(g['note'])} |")
            L.append("")
        else:
            L += ["**Cull rules:** none (the sources give appreciation points but no explicit cull rules).", ""]
        L += ["**Score rules (weighted into the pattern score)**", "",
              "| ID | What is measured | Scoring | Weight | Source and reference | Basis | Why |",
              "|---|---|---|---|---|---|---|"]
        for s in rules["scores"]:
            L.append(f"| {s['id']} | {_cell(_feature_text(s['feature'], cfg))} | {_describe_shape(s['shape'])} | "
                     f"{s['weight']:g} | {s['source']}: {_cell(s['ref'])} | {s['basis']} | {_cell(s['note'])} |")
        L.append("")

    L += ["## Not implemented (and why)", ""] + [f"- {x}" for x in cfg["not_implemented"]] + [""]
    return "\n".join(L)


# ------------------------------------------------------------------------ CLI
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seg")
    ap.add_argument("--pose")
    ap.add_argument("--images")
    ap.add_argument("--config", default="grader_config.yaml")
    ap.add_argument("--out", default="outputs/grades.csv")
    ap.add_argument("--truth", default=None)
    ap.add_argument("--save-debug", default=None)
    ap.add_argument("--rules-md", default=None, help="write the rule table to this Markdown file and exit")
    a = ap.parse_args()

    cfg = load_config(a.config)  # also validates the file
    if a.rules_md:
        Path(a.rules_md).parent.mkdir(parents=True, exist_ok=True)
        Path(a.rules_md).write_text(rules_markdown(cfg), encoding="utf-8")
        print(f"rule table written to {a.rules_md}")
        return
    if not (a.seg and a.pose and a.images):
        ap.error("--seg, --pose and --images are required (or use --rules-md)")

    from pipeline import OptiKoi  # imported here so grader.py works without ultralytics installed

    koi = OptiKoi(a.seg, a.pose, cfg["proportion"])
    truth = {}
    if a.truth:
        with open(a.truth, newline="", encoding="utf-8") as fh:
            truth = {r["file"]: r["grade"].strip() for r in csv.DictReader(fh)}
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    if a.save_debug:
        Path(a.save_debug).mkdir(parents=True, exist_ok=True)

    files = sorted(p for p in Path(a.images).rglob("*") if p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".bmp"})
    rows, pairs, recapture = [], Counter(), 0
    for f in files:
        img = cv2.imread(str(f))
        r, res, label = evaluate(koi, img, cfg)
        row = {"file": f.name, "variety": r["variety"], "variety_conf": round(r["variety_conf"], 3),
               "ratio": None if r["ratio"] is None else round(r["ratio"], 3),
               "proportion_score": None if r["proportion_score"] is None else round(r["proportion_score"], 3)}
        if res is None:
            row.update(grade=label, status="; ".join(r["issues"]) or "no variety / mask")
        else:
            row.update(grade=label, status=res["status"],
                       total=round(res.get("total", 0), 3), pattern=round(res.get("pattern_score", 0), 3),
                       gates="; ".join(res["gates"]))
            row.update({k: round(v, 3) for k, v in res["features"].items()})
            row.update({f"score_{rid}": round(c["score"], 3) for rid, c in res.get("components", {}).items()})
        row["expert_grade"] = truth.get(f.name)
        if row["grade"] == "RECAPTURE":
            recapture += 1
        elif row["expert_grade"]:
            pairs[(row["expert_grade"], row["grade"])] += 1
        rows.append(row)
        if a.save_debug and res and "masks" in res:
            cv2.imwrite(str(Path(a.save_debug) / f.name), colour_overlay(img, res))

    fields = list(dict.fromkeys(k for row in rows for k in row))
    with open(a.out, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, restval="")
        w.writeheader()
        w.writerows(rows)

    print(f"{len(rows)} images -> {a.out}  ({recapture} need re-capture)")
    if pairs:
        n = sum(pairs.values())
        hits = sum(c for (t, p), c in pairs.items() if t.lower() == p.lower())
        print(f"grade agreement with expert: {hits}/{n} = {100 * hits / n:.1f}%")
        for (t, p), c in sorted(pairs.items()):
            print(f"  expert {t:5s} -> system {p:5s}: {c}")


if __name__ == "__main__":
    main()