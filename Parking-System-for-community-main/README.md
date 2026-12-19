# Vehicle Number Plate Reader for Society Gates (ANPR)

A final-year diploma project for an Indian residential society gate monitoring system.
It captures vehicle frames from a webcam/camera, detects the license plate using **YOLOv8**, extracts text with **EasyOCR**, checks the cleaned number against registered society vehicles in **SQLite** (via **SQLAlchemy**), logs `ENTRY`/`EXIT` events, raises alerts for unregistered vehicles, and displays everything on a **FastAPI** web dashboard.

---

## Project Structure

```text
.
├── app/
│   ├── main.py          # FastAPI entry point, lifespan startup (DB init + seed)
│   ├── database.py      # SQLAlchemy engine, SessionLocal, Base, and get_db()
│   ├── models.py        # ORM tables: User, Vehicle, VehicleLog, Alert
│   ├── schemas.py       # Pydantic request/response schemas
│   ├── security.py      # Password hashing helpers (bcrypt)
│   └── routers/         # API route modules (auth, vehicles, logs, alerts, camera)
├── anpr/
│   ├── detector.py      # YOLOv8 license plate detector
│   ├── ocr.py           # EasyOCR text reader & Indian plate cleaner
│   └── pipeline.py      # End-to-end frame -> detect -> OCR -> DB logging pipeline
├── static/              # CSS and JavaScript for the dashboard
├── templates/           # HTML templates served by FastAPI
├── data/                # Local SQLite database and captured plate snapshots
├── tests/               # Pytest unit & integration tests
├── requirements.txt
└── README.md
```

---

## Setup & Installation

### 1. Create a virtual environment (recommended)
```bash
python -m venv venv
```

Activate it:
- **Windows (PowerShell):**
  ```powershell
  .\venv\Scripts\Activate.ps1
  ```
- **Linux / macOS:**
  ```bash
  source venv/bin/activate
  ```

### 2. Install dependencies
```bash
pip install -r requirements.txt
```

### 3. Run the application (Web Dashboard + Live Camera Pipeline)

Open **two terminals** inside the project folder (with your virtual environment activated):

**Terminal 1 — FastAPI Backend & Web Dashboard:**
```bash
uvicorn app.main:app --reload
```
Open your browser at:
- Dashboard: http://127.0.0.1:8000 (default admin login: `admin` / `admin123`)
- Interactive API docs (Swagger UI): http://127.0.0.1:8000/docs

**Terminal 2 — Live Camera ANPR Pipeline:**
```bash
# Entry gate camera on laptop webcam (index 0)
python -m anpr.pipeline --source 0 --mode entry

# Or exit gate / video file / auto-toggle mode
python -m anpr.pipeline --source path/to/gate_video.mp4 --mode auto
```
Both processes share `data/society_gate.db` (SQLite WAL mode enabled) and `data/captures/last_plate.jpg`, so detections from Terminal 2 automatically appear on the dashboard in Terminal 1 every 5 seconds.

### 4. Run tests
```bash
python -m pytest -v
```

### 5. Evaluate detection & OCR accuracy
Prepare a folder of test images (`data/test_images/`) and a `labels.csv` file (`filename,true_plate`), then run:
```bash
python -m tests.evaluate --images-dir data/test_images --labels data/test_images/labels.csv --output data/eval_results.csv
```
It prints detection rate, exact-match OCR accuracy, character-level accuracy, average time per image, and saves the per-image results CSV.

---

## Training & Testing the Plate Detector (YOLOv8)

### 1. Download a License Plate Dataset
- **Roboflow Universe:** Search for *Indian License Plate* (or *License Plate Detection*), choose **Download Dataset -> Format: YOLOv8**, and extract the ZIP into `data/dataset/` so `data/dataset/data.yaml` exists.
- **Kaggle:** Download a YOLO-format Indian number plate dataset (`train/`, `valid/`, `data.yaml`) and extract it into `data/dataset/`. Verify `train:` and `val:` paths in `data/dataset/data.yaml`.

### 2. Fine-tune YOLOv8n (CPU Friendly, 50 Epochs)
```bash
python train_plate.py --data data/dataset/data.yaml --epochs 50
```
Once finished, `best.pt` is automatically copied to `models/plate.pt`.

### 3. Test Detection on Image or Webcam
```bash
python test_detector.py --source 0
python test_detector.py --source path/to/car.jpg --save data/output.jpg
```

---

## Default Seed Data (Created Automatically on First Startup)

- **Admin Account:** `admin` / `admin123` (role: `admin`, password stored as bcrypt hash)
- **Sample Registered Vehicles:**
  - `MH12AB1234` — Rajesh Sharma (Flat `A-101`)
  - `DL01CA9988` — Priya Verma (Flat `B-204`)
  - `KA03MG4567` — Suresh Nair (Flat `C-302`)

---

## Switching from SQLite to MySQL

Set the `DATABASE_URL` environment variable (or in a `.env` file) and uncomment `pymysql` in `requirements.txt`:

```env
DATABASE_URL=mysql+pymysql://username:password@localhost:3306/society_gate
```
