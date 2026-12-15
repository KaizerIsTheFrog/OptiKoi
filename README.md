# OptiKoi – Automatic Selection for Young Koi

OptiKoi looks at a photo of a young koi (tosai), names its variety and grades it as **A**, **B** or **Cull**.
It is a final year project prototype that simulates a selection station: a camera captures one fish at a time
and the result is shown in a browser.

## Features

- **Variety identification**: a YOLOv8 instance-segmentation model outlines the fish and recognises six
  varieties: Kohaku, Sanke, Showa, Asagi, Hi Utsuri and Shiro Utsuri.
- **Body proportions**: a YOLOv8-pose model marks five points (snout, head end, midpoint, tail base, tail tip).
  From these the system measures the head : whole-length ratio (snout to tail base). The target is 1:4 to 1:5.
- **Rule-based grading**: the grader measures the red, white, black (sumi) and blue areas inside the fish
  outline. It applies variety-specific cull rules and weighted pattern scores, then combines
  70% pattern score with 30% proportion score into A / B / Cull. Every rule names its published source,
  and all numbers live in `src/grader_config.yaml`.
- **Quality checks**: if the keypoints are unreliable, the fish is bent or the ratio is implausible, the
  image is marked **re-capture** instead of being graded.
- **Browser UI**: live camera preview, one-click capture (or the Space key), the variety, grade and score
  breakdown, an analysis image showing the colour regions and keypoints, and the cull rules that fired.
- **Manual override**: change the variety (the fish is re-graded with that variety's rules) and/or the grade,
  with a reason. Overrides are stored next to the original prediction.
- **History**: every capture is saved with its images, and the list can be exported to CSV.
- **Camera sources**: the laptop webcam, a Raspberry Pi camera over the network, or an uploaded image.
- **Cloud records (optional)**: records are uploaded in the background to a PHP/MySQL server with a
  password-protected viewer page. They are queued and retried while offline.

## How it works

```
camera ──► segmentation model ──► variety + fish outline ─┐
       └─► pose model ──────────► 5 keypoints ─► ratio ───┼─► rule-based grader ─► A / B / Cull
                                                          │   (grader_config.yaml)
                                                          └─► quality checks ─► re-capture
```

## Project layout

| Path | Contents |
|---|---|
| `models/` | Trained weights: `seg_best.pt` (variety + outline), `key_best.pt` (keypoints) |
| `src/app.py` | Web UI (Flask): capture, results, override, history |
| `src/pipeline.py` | Runs both models and measures the body proportions |
| `src/grader.py`, `src/grader_config.yaml` | Grading engine and its rules, thresholds and sources |
| `src/cloud_sync.py` | Background upload of records to the server |
| `pi/pi_camera_server.py` | Runs on the Raspberry Pi and serves camera images |
| `server/optikoi/` | Record server (PHP + MySQL) for cPanel-style web hosting |

## Setup

### 1. Install (laptop / PC)

Requires Python 3.10 or newer. An NVIDIA GPU is recommended; the models also run on the CPU, but slower.

```bash
git clone https://github.com/KaizerIsTheFrog/OptiKoi.git
cd OptiKoi
pip install -r requirements.txt
```

For GPU speed, install the CUDA build of PyTorch from https://pytorch.org first.

### 2. Run the web UI

```bash
cd src
python app.py
```

Open **http://localhost:5000** in Chrome or Edge, allow camera access, and press **Capture & analyse**.
Browsers only allow the webcam on `localhost` or `https://`. History is saved in `outputs/app/`.

Useful options: `--port 5000`, `--store <folder>`, `--no-cloud`.

### 3. Batch evaluation (optional)

With test images sorted into one folder per variety (e.g. `dataset/Test/Kohaku/...`):

```bash
cd src
python pipeline.py --seg ../models/seg_best.pt --pose ../models/key_best.pt --images ../dataset/Test --out ../outputs/uat.csv
python grader.py   --seg ../models/seg_best.pt --pose ../models/key_best.pt --images ../dataset/Test --out ../outputs/grades.csv --save-debug ../outputs/debug
python grader.py   --config grader_config.yaml --rules-md ../outputs/grading_rules.md   # rule table with sources
```

`pipeline.py` reports variety accuracy. `grader.py` writes every grade, the rule that decided it and each
measured feature. Pass `--truth expert_grades.csv` (columns `file,grade`) to compare against expert grades.

### 4. Raspberry Pi camera (optional)

Target hardware: Raspberry Pi 4B with Pi Camera Module v1.3 (OV5647), Raspberry Pi OS 64-bit.

1. With the Pi off, connect the ribbon to the **CAMERA** port (silver contacts facing the HDMI ports).
2. On the Pi, run `rpicam-hello --list-cameras`. It should list `ov5647`. If you get "No cameras available",
   set `camera_auto_detect=0` and add `dtoverlay=ov5647` in `/boot/firmware/config.txt`, then reboot.
3. Copy `pi/pi_camera_server.py` to the Pi, then:
   ```bash
   sudo apt install -y python3-picamera2 python3-flask python3-opencv
   python3 pi_camera_server.py --width 1296 --height 972 --lock-colour
   ```
4. In the UI choose **Source → Raspberry Pi camera** and enter `http://raspberrypi.local:8000`
   (or `http://<pi-ip>:8000`).

Point the camera at the fish before starting: `--lock-colour` fixes exposure and white balance so the
colour measurements stay consistent between captures.

### 5. Cloud records (optional)

Needs web hosting with PHP 8.1+ and MySQL/MariaDB (e.g. cPanel shared hosting) and HTTPS.

1. In cPanel, create a MySQL database and a user with all privileges on it.
2. Upload the contents of `server/optikoi/` to `public_html/optikoi/`.
3. On the server, copy `config.sample.php` to `config.php` and fill in the database details, a long random
   `api_key` (`python -c "import secrets; print(secrets.token_urlsafe(32))"`) and a strong `view_password`.
   The table is created automatically on first use.
4. Check: `https://<your-domain>/optikoi/` shows a sign-in page, and `.../optikoi/config.php` returns **403**.
5. On the laptop, copy `src/cloud.sample.yaml` to `src/cloud.yaml`, then set `url` to
   `https://<your-domain>/optikoi` and `api_key` to the same key.
6. Start `app.py`. It prints `cloud upload: connected ...` and the header shows **Cloud: up to date**.

`src/cloud.yaml` and `server/optikoi/config.php` contain secrets and are git-ignored. Never commit them.

## Configuration

- **Grading rules**: edit `src/grader_config.yaml` to change colour thresholds, cull rules, score weights,
  the A/B cut-offs (`grades`), the pattern/proportion weights (`weights`) and the proportion target
  (`proportion.ratio_range`). The file is validated on load.
- **Models**: retrain with Ultralytics YOLOv8 (segmentation: 6 classes; pose: 5 keypoints in the order
  Snout, HeadEnd, MidPoint, TailBase, TailTip) and replace the files in `models/`.

## Results and limitations

On 96 held-out images of the six varieties, variety accuracy was **92.7%**. All errors involved Showa,
mostly Showa–Sanke confusion.

- The grading thresholds are starting values chosen by the project team and have not yet been calibrated
  against expert grades. Showa and Sanke are currently culled too often.
- Only the six varieties are known. A fish of another variety is forced into one of them.
- Photos of a screen and real tank photos differ in colour, so recalibrate on images from the actual camera.
- Deformities, skin quality, swimming behaviour and fin condition are not assessed.

Datasets are not included in this repository.
