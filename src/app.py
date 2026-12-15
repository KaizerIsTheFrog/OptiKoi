"""OptiKoi browser UI: capture a koi image -> variety + grade, with history and manual override.

Run (from the src folder):
    python app.py
then open  http://localhost:5000  in Chrome or Edge.

Camera sources (chosen on the page):
  - Laptop camera   the browser grabs a frame from the webcam and uploads it.
                    Browsers only allow camera access on http://localhost or https://.
  - Raspberry Pi    the server fetches a JPEG from <pi address>/capture
                    (run ../pi/pi_camera_server.py on the Pi).
  - Upload image    pick an image file.

History (images, overlays, SQLite database) is stored in outputs/app/.

Upload to the record server (optional): copy cloud.sample.yaml to cloud.yaml and fill it in.
Records are then uploaded in the background (see cloud_sync.py); use --no-cloud to switch it off.
"""
import argparse
import csv
import io
import json
import sqlite3
import threading
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
from flask import Flask, Response, jsonify, render_template, request, send_from_directory

from cloud_sync import CloudSync, load_cloud_config
from grader import OVERLAY_BGR, _feature_text, _norm, evaluate, load_config
from pipeline import IGNORE_CLASSES, OptiKoi

SRC = Path(__file__).resolve().parent
ROOT = SRC.parent
GRADES = ["A", "B", "Cull"]
KPT_NAMES = ["Snout", "HeadEnd", "Mid", "TailBase", "TailTip"]
DISPLAY = {"hiutsuri": "Hi Utsuri", "shiroutsuri": "Shiro Utsuri"}

app = Flask(__name__, template_folder=str(SRC / "templates"), static_folder=str(SRC / "static"))
S = {}  # runtime state, filled in main(): koi, cfg, store, lock, varieties

SCHEMA = """
CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    source TEXT,
    image TEXT NOT NULL,
    overlay TEXT NOT NULL,
    pred_variety TEXT,
    variety_conf REAL,
    pred_grade TEXT,
    total REAL,
    pattern REAL,
    proportion REAL,
    ratio REAL,
    detail TEXT,
    ovr_variety TEXT,
    ovr_grade TEXT,
    ovr_note TEXT,
    ovr_ts TEXT,
    ovr_detail TEXT
)"""


def migrate(con):
    """Columns for cloud upload: uid (global id), rev (bumped on every change), synced_rev (last uploaded rev).
    Works on history databases created before cloud upload existed."""
    cols = {r[1] for r in con.execute("PRAGMA table_info(history)")}
    for name, ddl in (("uid", "TEXT"), ("rev", "INTEGER NOT NULL DEFAULT 1"),
                      ("synced_rev", "INTEGER NOT NULL DEFAULT 0")):
        if name not in cols:
            con.execute(f"ALTER TABLE history ADD COLUMN {name} {ddl}")
    for (rid,) in con.execute("SELECT id FROM history WHERE uid IS NULL").fetchall():
        con.execute("UPDATE history SET uid = ? WHERE id = ?", (str(uuid.uuid4()), rid))
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_history_uid ON history(uid)")
    con.execute("CREATE TABLE IF NOT EXISTS sync_deletes (uid TEXT PRIMARY KEY)")


def cloud_kick():
    if S.get("cloud"):
        S["cloud"].kick()


class ApiError(Exception):
    pass


@app.errorhandler(ApiError)
def _api_error(e):
    return jsonify(error=str(e)), 400


# ----------------------------------------------------------------- helpers
def db():
    con = sqlite3.connect(S["store"] / "history.db")
    con.row_factory = sqlite3.Row
    return con


def label(variety):
    return DISPLAY.get(_norm(variety), variety) if variety else None


def _num(x):
    return None if x is None else float(x)


def run(img, variety=None):
    with S["lock"]:  # one GPU inference at a time
        return evaluate(S["koi"], img, S["cfg"], variety)


def make_overlay(img, r, res):
    """Colour regions used by the grader + fish outline + keypoint skeleton."""
    vis = img.copy()
    if res and res.get("masks"):
        for name, m in res["masks"].items():
            sel = m > 0
            vis[sel] = (0.55 * vis[sel] + 0.45 * np.array(OVERLAY_BGR[name])).astype(np.uint8)
    th = max(2, round(max(img.shape[:2]) / 450))
    if r["mask"] is not None:
        cnts, _ = cv2.findContours(r["mask"], cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cv2.drawContours(vis, cnts, -1, (0, 255, 0), th)
    if r["kpts"] is not None and len(r["kpts"]) == len(KPT_NAMES):
        pts = [tuple(int(v) for v in p) for p in r["kpts"]]
        for a, b in zip(pts[:-1], pts[1:]):
            cv2.line(vis, a, b, (255, 255, 255), th)
        scale = 0.4 * th
        for k, p in enumerate(pts):
            cv2.circle(vis, p, th * 3, (0, 0, 255), -1)
            org = (p[0] + th * 4, p[1] - th * 3)
            cv2.putText(vis, KPT_NAMES[k], org, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), th + 2)
            cv2.putText(vis, KPT_NAMES[k], org, cv2.FONT_HERSHEY_SIMPLEX, scale, (255, 255, 255), max(1, th - 1))
    return vis


def summarise(r, res, grade_label, variety):
    """JSON-safe description of one grading run."""
    out = {"variety": variety, "grade": grade_label, "status": None,
           "variety_conf": _num(r["variety_conf"]), "ratio": _num(r["ratio"]),
           "straightness": _num(r["straightness"]), "proportion_score": _num(r["proportion_score"]),
           "issues": list(r["issues"]), "gates": [], "components": [], "total": None, "pattern": None}
    if res is None:
        return out
    out["status"] = res["status"]
    out["gates"] = list(res["gates"])
    if res["status"] != "ok":
        return out
    out.update(total=_num(res["total"]), pattern=_num(res["pattern_score"]))
    rules = {s["id"]: s for s in S["cfg"]["varieties"][_norm(variety)]["scores"]}
    for rid, c in res["components"].items():
        out["components"].append({
            "id": rid, "what": _feature_text(c["feature"], S["cfg"]), "value": _num(c["value"]),
            "score": _num(c["score"]), "weight": _num(c["weight"]), "source": c["source"],
            "note": rules[rid].get("note", "")})
    return out


def record(row):
    d = dict(row)
    d["detail"] = json.loads(d["detail"] or "{}")
    d["ovr_detail"] = json.loads(d["ovr_detail"]) if d["ovr_detail"] else None
    d["image_url"] = f"/media/images/{d['image']}"
    d["overlay_url"] = f"/media/overlays/{d['overlay']}"
    d["ovr_overlay_url"] = (f"/media/overlays/{d['ovr_detail']['overlay']}"
                            if d["ovr_detail"] and d["ovr_detail"].get("overlay") else None)
    d["system_grade"] = d["ovr_detail"]["grade"] if d["ovr_detail"] else d["pred_grade"]
    d["final_variety"] = d["ovr_variety"] or d["pred_variety"]
    d["final_grade"] = d["ovr_grade"] or d["system_grade"]
    d["overridden"] = bool(d["ovr_variety"] or d["ovr_grade"])
    d["cloud"] = (("synced" if d["rev"] == d["synced_rev"] else "pending") if S.get("cloud") else None)
    return d


def get_row(rid):
    with db() as con:
        row = con.execute("SELECT * FROM history WHERE id = ?", (rid,)).fetchone()
    if row is None:
        raise ApiError(f"history item {rid} not found")
    return row


def fetch_pi(url):
    p = urllib.parse.urlparse((url or "").strip())
    if p.scheme not in ("http", "https") or not p.netloc:
        raise ApiError("Enter the Pi address, e.g. http://raspberrypi.local:8000")
    try:
        with urllib.request.urlopen(url.strip().rstrip("/") + "/capture", timeout=10) as resp:
            data = resp.read()
    except Exception as e:  # noqa: BLE001 - report any network problem to the user
        raise ApiError(f"Could not get an image from the Pi camera: {e}")
    return data


def decode(data):
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) if data else None
    if img is None:
        raise ApiError("The image could not be read")
    return img


# ------------------------------------------------------------------ routes
@app.get("/")
def index():
    return render_template("index.html")


@app.get("/media/<kind>/<path:name>")
def media(kind, name):
    if kind not in ("images", "overlays"):
        raise ApiError("unknown media folder")
    return send_from_directory(S["store"] / kind, name)


@app.get("/api/meta")
def api_meta():
    p = S["cfg"]["proportion"]
    return jsonify(
        varieties=[{"value": v, "label": label(v), "has_rules": _norm(v) in S["cfg"]["varieties"]}
                   for v in S["varieties"]],
        grades=GRADES, ratio_range=p["ratio_range"],
        thresholds={"A": S["cfg"]["grades"]["A"], "B": S["cfg"]["grades"]["B"]},
        weights=S["cfg"]["weights"])


@app.post("/api/analyze")
def api_analyze():
    source = request.form.get("source", "upload")
    if source == "pi":
        data = fetch_pi(request.form.get("pi_url"))
    else:
        f = request.files.get("image")
        if f is None:
            raise ApiError("No image received")
        data = f.read()
    img = decode(data)

    r, res, grade_label = run(img)
    detail = summarise(r, res, grade_label, r["variety"])

    now = datetime.now()
    stem = now.strftime("%Y%m%d_%H%M%S_%f")
    cv2.imwrite(str(S["store"] / "images" / f"{stem}.jpg"), img, [cv2.IMWRITE_JPEG_QUALITY, 95])
    cv2.imwrite(str(S["store"] / "overlays" / f"{stem}.jpg"), make_overlay(img, r, res),
                [cv2.IMWRITE_JPEG_QUALITY, 90])
    with db() as con:
        cur = con.execute(
            "INSERT INTO history (ts, source, image, overlay, pred_variety, variety_conf, pred_grade, "
            "total, pattern, proportion, ratio, detail, uid) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (now.isoformat(timespec="seconds"), source, f"{stem}.jpg", f"{stem}.jpg", r["variety"],
             detail["variety_conf"], grade_label, detail["total"], detail["pattern"],
             detail["proportion_score"], detail["ratio"], json.dumps(detail), str(uuid.uuid4())))
        rid = cur.lastrowid
    cloud_kick()
    return jsonify(record(get_row(rid)))


@app.get("/api/history")
def api_history():
    limit = min(int(request.args.get("limit", 200)), 2000)
    with db() as con:
        rows = con.execute("SELECT * FROM history ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return jsonify([record(r) for r in rows])


@app.get("/api/history/<int:rid>")
def api_history_item(rid):
    return jsonify(record(get_row(rid)))


@app.post("/api/history/<int:rid>/override")
def api_override(rid):
    body = request.get_json(silent=True) or {}
    variety = (body.get("variety") or "").strip() or None
    grade_ = (body.get("grade") or "").strip() or None
    note = (body.get("note") or "").strip()
    row = get_row(rid)

    if variety and variety not in S["varieties"]:
        raise ApiError(f"unknown variety '{variety}'")
    if grade_ and grade_ not in GRADES:
        raise ApiError(f"grade must be one of {GRADES}")
    if variety == row["pred_variety"]:
        variety = None
    if not variety and not grade_:
        raise ApiError("Choose a different variety and/or a grade (or use Reset to remove the override)")

    ovr_detail = None
    if variety:  # re-grade the same image with the rules of the chosen variety
        stem = Path(row["image"]).stem
        img = cv2.imread(str(S["store"] / "images" / row["image"]))
        if img is None:
            raise ApiError("The stored image for this item is missing")
        r, res, grade_label = run(img, variety)
        ovr_detail = summarise(r, res, grade_label, variety)
        ovr_detail["overlay"] = f"{stem}_ovr.jpg"
        cv2.imwrite(str(S["store"] / "overlays" / ovr_detail["overlay"]), make_overlay(img, r, res),
                    [cv2.IMWRITE_JPEG_QUALITY, 90])
    if grade_ and not variety and grade_ == row["pred_grade"]:
        raise ApiError("That is already the system's grade")

    with db() as con:
        con.execute("UPDATE history SET ovr_variety=?, ovr_grade=?, ovr_note=?, ovr_ts=?, ovr_detail=?, "
                    "rev=rev+1 WHERE id=?",
                    (variety, grade_, note, datetime.now().isoformat(timespec="seconds"),
                     json.dumps(ovr_detail) if ovr_detail else None, rid))
    cloud_kick()
    return jsonify(record(get_row(rid)))


@app.delete("/api/history/<int:rid>/override")
def api_override_reset(rid):
    get_row(rid)
    with db() as con:
        con.execute("UPDATE history SET ovr_variety=NULL, ovr_grade=NULL, ovr_note=NULL, ovr_ts=NULL, "
                    "ovr_detail=NULL, rev=rev+1 WHERE id=?", (rid,))
    cloud_kick()
    return jsonify(record(get_row(rid)))


@app.delete("/api/history/<int:rid>")
def api_delete(rid):
    row = get_row(rid)
    stem = Path(row["image"]).stem
    for p in (S["store"] / "images" / row["image"], S["store"] / "overlays" / row["overlay"],
              S["store"] / "overlays" / f"{stem}_ovr.jpg"):
        p.unlink(missing_ok=True)
    with db() as con:
        con.execute("DELETE FROM history WHERE id=?", (rid,))
        if S.get("cloud"):  # remove it from the server too (on the next upload)
            con.execute("INSERT OR IGNORE INTO sync_deletes (uid) VALUES (?)", (row["uid"],))
    cloud_kick()
    return jsonify(ok=True)


@app.get("/api/sync")
def api_sync_status():
    return jsonify(S["cloud"].status() if S.get("cloud") else {"enabled": False})


@app.post("/api/sync")
def api_sync_now():
    if not S.get("cloud"):
        raise ApiError("Cloud upload is not configured (see src/cloud.sample.yaml)")
    S["cloud"].kick()
    return jsonify(S["cloud"].status())


@app.get("/api/history.csv")
def api_history_csv():
    with db() as con:
        rows = [record(r) for r in con.execute("SELECT * FROM history ORDER BY id").fetchall()]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "time", "source", "image", "system_variety", "variety_conf", "system_grade",
                "total", "pattern", "proportion", "ratio", "final_variety", "final_grade",
                "overridden", "override_note", "issues", "cull_rules"])
    for d in rows:
        det = d["ovr_detail"] or d["detail"]
        w.writerow([d["id"], d["ts"], d["source"], d["image"], d["pred_variety"], d["variety_conf"],
                    d["pred_grade"], d["total"], d["pattern"], d["proportion"], d["ratio"],
                    d["final_variety"], d["final_grade"], d["overridden"], d["ovr_note"] or "",
                    "; ".join(det.get("issues", [])), "; ".join(det.get("gates", []))])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=optikoi_history.csv"})


# -------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="OptiKoi web UI")
    ap.add_argument("--seg", default=str(ROOT / "models" / "seg_best.pt"))
    ap.add_argument("--pose", default=str(ROOT / "models" / "key_best.pt"))
    ap.add_argument("--config", default=str(SRC / "grader_config.yaml"))
    ap.add_argument("--store", default=str(ROOT / "outputs" / "app"), help="where history is saved")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5000)
    ap.add_argument("--cloud-config", default=str(SRC / "cloud.yaml"), help="record upload settings")
    ap.add_argument("--no-cloud", action="store_true", help="do not upload records")
    a = ap.parse_args()

    store = Path(a.store)
    for sub in ("images", "overlays"):
        (store / sub).mkdir(parents=True, exist_ok=True)
    S["store"] = store
    S["cfg"] = load_config(a.config)
    print("loading models ...")
    S["koi"] = OptiKoi(a.seg, a.pose, S["cfg"]["proportion"])
    S["koi"].analyze(np.zeros((640, 640, 3), np.uint8))  # warm-up so the first capture is fast
    S["varieties"] = [n for n in S["koi"].seg.names.values() if _norm(n) not in IGNORE_CLASSES]
    S["lock"] = threading.Lock()
    with db() as con:
        con.execute(SCHEMA)
        migrate(con)

    cloud_cfg = None if a.no_cloud else load_cloud_config(a.cloud_config)
    if cloud_cfg:
        S["cloud"] = CloudSync(cloud_cfg, store, db, record)
        try:
            n = S["cloud"].test()["records"]
            print(f"cloud upload: connected to {cloud_cfg['url']} ({n} records on the server)")
        except Exception as e:  # noqa: BLE001 - still start; uploads are retried in the background
            print(f"cloud upload: cannot reach the server yet ({e}); will keep retrying")
        S["cloud"].start()
    else:
        print("cloud upload: off (no cloud.yaml)")

    print(f"OptiKoi UI: http://localhost:{a.port}")
    app.run(host=a.host, port=a.port, threaded=True, debug=False)


if __name__ == "__main__":
    main()
