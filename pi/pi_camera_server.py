"""OptiKoi Raspberry Pi camera server (runs ON THE PI, not on the laptop).

The laptop runs the models and the UI; the Pi only provides images:
    GET /capture  -> one full-quality JPEG (the UI sends this to the models)
    GET /stream   -> MJPEG live preview for the browser
    GET /health   -> "ok"

Setup on Raspberry Pi OS (Bookworm or later, camera module connected):
    sudo apt install -y python3-picamera2 python3-flask python3-opencv
    python3 pi_camera_server.py --lock-colour

Then in the OptiKoi UI choose "Raspberry Pi camera" and enter  http://<pi-ip>:8000
(find the IP with `hostname -I` on the Pi, or try http://raspberrypi.local:8000).

--lock-colour fixes exposure and white balance after a short warm-up so colours do not drift
between captures (important: the grader measures red / white / black by colour).
Point the camera at the screen showing the fish before starting so it locks on the right exposure.
"""
import argparse
import threading
import time

import cv2
from flask import Flask, Response
from picamera2 import Picamera2

app = Flask(__name__)
cam = None
lock = threading.Lock()


def grab_jpeg(quality):
    with lock:
        frame = cam.capture_array("main")  # RGB888 format = B, G, R byte order, as OpenCV expects
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise RuntimeError("JPEG encoding failed")
    return buf.tobytes()


@app.get("/health")
def health():
    return "ok"


@app.get("/capture")
def capture():
    return Response(grab_jpeg(95), mimetype="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/stream")
def stream():
    def frames():
        while True:
            jpg = grab_jpeg(70)
            yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpg + b"\r\n"
            time.sleep(0.07)  # ~12 fps preview is enough
    return Response(frames(), mimetype="multipart/x-mixed-replace; boundary=frame")


def main():
    global cam
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--width", type=int, default=1920)
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--lock-colour", action="store_true", help="fix exposure + white balance after warm-up")
    a = ap.parse_args()

    cam = Picamera2()
    cam.configure(cam.create_video_configuration(main={"size": (a.width, a.height), "format": "RGB888"}))
    cam.start()
    time.sleep(2)  # let auto exposure / white balance settle
    if a.lock_colour:
        md = cam.capture_metadata()
        cam.set_controls({"AeEnable": False, "AwbEnable": False,
                          "ExposureTime": md["ExposureTime"], "AnalogueGain": md["AnalogueGain"],
                          "ColourGains": md["ColourGains"]})
        print(f"locked: exposure {md['ExposureTime']} us, gain {md['AnalogueGain']:.2f}, "
              f"colour gains {md['ColourGains']}")
    print(f"OptiKoi Pi camera on port {a.port}: /capture /stream /health")
    app.run(host="0.0.0.0", port=a.port, threaded=True)


if __name__ == "__main__":
    main()
