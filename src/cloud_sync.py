"""Uploads OptiKoi history records to the record server (server/optikoi, e.g. https://youcanyouup.com.my/optikoi).

The models still run on the laptop; only the results (plus the photo and the analysis image) are uploaded.
Uploading runs in a background thread, so the UI never waits for the internet:
  - a new capture, an override or a reset marks the record as "pending" and wakes the uploader;
  - a failed upload (no internet, server down) is simply retried later;
  - deleting a record locally also deletes it on the server.

Settings come from src/cloud.yaml (copy cloud.sample.yaml; the file is git-ignored because it holds the API key).
"""
import json
import re
import socket
import threading
import urllib.parse
from datetime import datetime
from pathlib import Path

import requests
import yaml


def load_cloud_config(path):
    """Returns the settings dict, or None if the file is missing or upload is disabled."""
    p = Path(path)
    if not p.is_file():
        return None
    cfg = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if not cfg.get("enabled", True):
        return None
    for key in ("url", "api_key"):
        if not cfg.get(key) or str(cfg[key]).startswith("PASTE_"):
            raise ValueError(f"{p.name}: set '{key}'")
    return cfg


class CloudSync:
    def __init__(self, cfg, store, db, record):
        url = str(cfg["url"]).strip().rstrip("/")
        u = urllib.parse.urlparse(url)
        if u.scheme != "https" and u.hostname not in ("localhost", "127.0.0.1"):
            raise ValueError("cloud url must start with https:// (the API key is sent with every request)")
        device = str(cfg.get("device_id") or socket.gethostname())
        self.device_id = re.sub(r"[^A-Za-z0-9_.-]", "-", device)[:64]
        self.endpoint = url + "/api/records.php"
        self.headers = {"X-API-Key": str(cfg["api_key"]), "User-Agent": "OptiKoi-app"}
        self.interval = max(5, int(cfg.get("interval_seconds", 30)))
        self.store, self.db, self.record = Path(store), db, record
        self.last_ok = self.last_error = self.last_attempt = None
        self._wake = threading.Event()
        self._busy = threading.Lock()

    # ------------------------------------------------------------ public
    def start(self):
        threading.Thread(target=self._loop, name="optikoi-cloud", daemon=True).start()
        self.kick()

    def kick(self):
        """Ask the background thread to upload now."""
        self._wake.set()

    def test(self):
        r = requests.get(self.endpoint, headers=self.headers, timeout=15)
        return self._check(r)

    def status(self):
        con = self.db()
        try:
            pending = con.execute("SELECT COUNT(*) FROM history WHERE rev != synced_rev").fetchone()[0]
            pending += con.execute("SELECT COUNT(*) FROM sync_deletes").fetchone()[0]
        finally:
            con.close()
        return {"enabled": True, "url": self.endpoint.rsplit("/api/", 1)[0], "device_id": self.device_id,
                "pending": pending, "last_ok": self.last_ok, "last_error": self.last_error,
                "last_attempt": self.last_attempt}

    # ----------------------------------------------------------- internal
    def _loop(self):
        while True:
            self._wake.wait(self.interval)
            self._wake.clear()
            try:
                self.flush()
            except Exception as e:  # noqa: BLE001 - keep the thread alive, show the error in the UI
                self.last_error = f"{type(e).__name__}: {e}"[:300]

    @staticmethod
    def _check(r):
        try:
            body = r.json()
        except ValueError:
            body = {"error": r.text[:200].strip() or r.reason}
        if r.status_code != 200 or not body.get("ok"):
            raise RuntimeError(f"server said HTTP {r.status_code}: {body.get('error', body)}")
        return body

    def flush(self):
        with self._busy:
            self.last_attempt = datetime.now().isoformat(timespec="seconds")
            con = self.db()
            try:
                deletes = [r[0] for r in con.execute("SELECT uid FROM sync_deletes").fetchall()]
                rows = con.execute("SELECT * FROM history WHERE rev != synced_rev ORDER BY id").fetchall()
            finally:
                con.close()
            for uid in deletes:
                self._check(requests.post(self.endpoint, data={"action": "delete", "uid": uid},
                                          headers=self.headers, timeout=30))
                self._exec("DELETE FROM sync_deletes WHERE uid = ?", (uid,))
            for row in rows:
                self._push(row)
            self.last_ok = datetime.now().isoformat(timespec="seconds")
            self.last_error = None

    def _exec(self, sql, args):
        con = self.db()
        try:
            with con:
                con.execute(sql, args)
        finally:
            con.close()

    def _push(self, row):
        d = self.record(row)
        det = d["ovr_detail"] or d["detail"]   # the grading currently in force
        payload = {
            "uid": d["uid"], "device_id": self.device_id, "local_id": d["id"], "captured_at": d["ts"],
            "source": d["source"], "pred_variety": d["pred_variety"], "variety_conf": d["variety_conf"],
            "pred_grade": d["pred_grade"], "final_variety": d["final_variety"], "final_grade": d["final_grade"],
            "overridden": d["overridden"], "ovr_note": d["ovr_note"] or "",
            "total": det.get("total"), "pattern": det.get("pattern"),
            "proportion": det.get("proportion_score"), "ratio": det.get("ratio"),
            "issues": "; ".join(det.get("issues", [])), "cull_rules": "; ".join(det.get("gates", [])),
            "detail": {"system": d["detail"], "override": d["ovr_detail"]},
        }
        overlay = d["ovr_detail"]["overlay"] if d["ovr_detail"] and d["ovr_detail"].get("overlay") else d["overlay"]
        paths = {"overlay": self.store / "overlays" / overlay}
        if row["synced_rev"] == 0:       # the photo never changes, so it is sent only the first time
            paths["image"] = self.store / "images" / d["image"]
        files = {}
        try:
            for field, p in paths.items():
                if p.is_file():
                    files[field] = (p.name, open(p, "rb"), "image/jpeg")
            self._check(requests.post(self.endpoint, data={"record": json.dumps(payload)}, files=files or None,
                                      headers=self.headers, timeout=60))
        finally:
            for _, fh, _ in files.values():
                fh.close()
        # only the version that was sent counts as synced; a newer edit stays pending
        self._exec("UPDATE history SET synced_rev = ? WHERE id = ?", (row["rev"], row["id"]))
