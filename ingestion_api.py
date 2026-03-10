import os
import re
import io
import uuid
import json
import logging
import hashlib
from datetime import datetime
from typing import Dict, Optional, List
from transformers import pipeline
import pytesseract
import pdfplumber
from PIL import Image
from fastapi import FastAPI, File, UploadFile, Depends, HTTPException, status, Request, Body
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from dotenv import load_dotenv
import secrets

# Load .env from the same directory as this file (fixes path issues)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

# Configure Tesseract OCR path (set TESSERACT_CMD in .env or use default)
TESSERACT_CMD = os.getenv("TESSERACT_CMD", r"C:\Program Files\Tesseract-OCR\tesseract.exe")
if os.path.exists(TESSERACT_CMD):
    pytesseract.pytesseract.tesseract_cmd = TESSERACT_CMD

# ─────────────────────────────────────────────
# App & Auth Setup
# ─────────────────────────────────────────────
app = FastAPI(title="MediFlow Ingestion API", version="3.0.0")
security = HTTPBasic()

# CORS — allow browser frontend to call the API
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Serve static files (frontend)
STATIC_DIR = os.path.join(BASE_DIR, "static")
os.makedirs(STATIC_DIR, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

@app.get("/", include_in_schema=False)
def serve_frontend():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))

APP_USERNAME = os.getenv("APP_USERNAME", "admin")
APP_PASSWORD = os.getenv("APP_PASSWORD", "mediflow123")

def authenticate(credentials: HTTPBasicCredentials = Depends(security)) -> str:
    """
    Validates username & password against .env credentials.
    Uses secrets.compare_digest to prevent timing attacks.
    """
    valid_username = secrets.compare_digest(credentials.username, APP_USERNAME)
    valid_password = secrets.compare_digest(credentials.password, APP_PASSWORD)

    if not (valid_username and valid_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password.",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


# ─────────────────────────────────────────────
# Logging & Audit Trail
# ─────────────────────────────────────────────
logging.basicConfig(level=logging.INFO)
app_logger = logging.getLogger("mediflow.app")

audit_logger = logging.getLogger("mediflow.audit")
audit_logger.setLevel(logging.INFO)
audit_handler = logging.FileHandler("audit_trail.log")
audit_handler.setFormatter(
    logging.Formatter('%(asctime)s | %(message)s', datefmt='%Y-%m-%dT%H:%M:%S')
)
audit_logger.addHandler(audit_handler)
audit_logger.propagate = False


def audit(action: str, user: str, detail: dict):
    entry = {"action": action, "user": user, "timestamp": datetime.utcnow().isoformat(), **detail}
    audit_logger.info(json.dumps(entry))


# ─────────────────────────────────────────────
# Format Detection by Extension
# Maps extension → (category, report_type)
#   category    → broad bucket  : document | image | structured
#   report_type → specific label: pdf | jpeg | dicom | hl7v2 | fhir_or_json ...
# ─────────────────────────────────────────────
EXTENSION_MAP = {
    ".pdf":  ("document",   "pdf"),
    ".txt":  ("document",   "text"),
    ".doc":  ("document",   "word"),
    ".docx": ("document",   "word"),
    ".jpg":  ("image",      "jpeg"),
    ".jpeg": ("image",      "jpeg"),
    ".png":  ("image",      "png"),
    ".dcm":  ("image",      "dicom"),
    ".hl7":  ("structured", "hl7v2"),
    ".json": ("structured", "fhir_or_json"),
    ".xml":  ("structured", "fhir_xml"),
    ".csv":  ("structured", "csv"),
}

MAX_FILE_SIZE_BYTES = 20 * 1024 * 1024  # 20 MB


def detect_format(filename: str):
    """Returns (ext, category, report_type) from file extension."""
    ext = os.path.splitext(filename)[1].lower()
    if ext not in EXTENSION_MAP:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file extension '{ext}'. Allowed: {list(EXTENSION_MAP.keys())}"
        )
    category, report_type = EXTENSION_MAP[ext]
    return ext, category, report_type


# ─────────────────────────────────────────────
# Format-Specific Normalizers
# ─────────────────────────────────────────────

def normalize_hl7(content: bytes) -> dict:
    """Parse MSH segment from HL7 v2 message."""
    try:
        text = content.decode("utf-8")
        lines = text.strip().split("\n")
        if not lines[0].startswith("MSH"):
            raise ValueError("Missing MSH segment")
        fields = lines[0].split("|")
        return {
            "sending_application": fields[2] if len(fields) > 2 else None,
            "sending_facility":    fields[3] if len(fields) > 3 else None,
            "message_type":        fields[8] if len(fields) > 8 else None,
            "message_control_id":  fields[9] if len(fields) > 9 else None,
            "raw_segment_count":   len(lines),
        }
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid HL7 content: {str(e)}")


def normalize_fhir(content: bytes) -> dict:
    """Extract key fields from a FHIR R4 JSON resource."""
    try:
        data = json.loads(content.decode("utf-8"))
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="File has .json extension but content is not valid JSON.")

    resource_type = data.get("resourceType")
    if not resource_type:
        return {"format": "generic_json", "keys": list(data.keys())}

    extracted = {"format": "FHIR_R4", "resource_type": resource_type}

    if resource_type == "DiagnosticReport":
        extracted.update({
            "status":     data.get("status"),
            "code":       data.get("code", {}).get("text"),
            "subject":    data.get("subject", {}).get("reference"),
            "issued":     data.get("issued"),
            "conclusion": data.get("conclusion"),
        })
    elif resource_type == "Patient":
        name = data.get("name", [{}])[0]
        extracted.update({
            "patient_id": data.get("id"),
            "name":       f"{' '.join(name.get('given', []))} {name.get('family', '')}".strip(),
            "gender":     data.get("gender"),
            "birth_date": data.get("birthDate"),
        })
    elif resource_type == "Bundle":
        extracted.update({
            "bundle_type": data.get("type"),
            "entry_count": len(data.get("entry", [])),
        })

    return extracted


# ─────────────────────────────────────────────
# Normalized Record Builder
# Single standard schema all downstream agents consume
# ─────────────────────────────────────────────

def build_record(
    job_id: str, filename: str, ext: str,
    category: str, report_type: str, user: str,
    checksum: str, size_bytes: int,
    extracted: Optional[dict] = None,
) -> dict:
    return {
        "job_id":          job_id,
        "original_name":   filename,
        "extension":       ext,
        "category":        category,
        "report_type":     report_type,
        "submitted_by":    user,
        "submitted_at":    datetime.utcnow().isoformat(),
        "size_bytes":      size_bytes,
        "checksum_sha256": checksum,
        "status":          "received",
        "pipeline_stage":  "ingestion",
        "extracted":       extracted or {},
    }


# ─────────────────────────────────────────────
# In-Memory Job Store (replace with Redis/DB later)
# ─────────────────────────────────────────────
job_store: Dict[str, dict] = {}

UPLOAD_DIR = "uploads"
os.makedirs(UPLOAD_DIR, exist_ok=True)
# Text classification pipeline (using a simple sentiment model for demo)
text_classifier = pipeline("text-classification", model="distilbert-base-uncased-finetuned-sst-2-english")

def classify_text(text: str) -> dict:
    result = text_classifier(text)
    return result[0]  # {'label': 'POSITIVE', 'score': 0.99}

def ocr_image(file_path: str) -> str:
    """Opens an image from disk and extracts text using Tesseract OCR."""
    img = Image.open(file_path)
    text = pytesseract.image_to_string(img)
    return text


def extract_text_from_pdf(file_path: str) -> str:
    """
    Extracts text from a PDF file.
    - First tries pdfplumber (fast, works for digital/typed PDFs).
    - If no text found, falls back to pdf2image + pytesseract OCR
      (for scanned/image-based PDFs).
    """
    # Step 1: Try pdfplumber for digital text
    try:
        with pdfplumber.open(file_path) as pdf:
            pages_text = []
            for page in pdf.pages:
                page_text = page.extract_text()
                if page_text:
                    pages_text.append(page_text)
            if pages_text:
                return "\n".join(pages_text)
    except Exception as e:
        app_logger.warning(f"pdfplumber failed for {file_path}: {e}")

    # Step 2: Fallback — convert pages to images and OCR each page
    try:
        from pdf2image import convert_from_path
        images = convert_from_path(file_path)
        ocr_pages = []
        for img in images:
            ocr_pages.append(pytesseract.image_to_string(img))
        return "\n".join(ocr_pages)
    except Exception as e:
        app_logger.warning(f"pdf2image OCR fallback failed for {file_path}: {e}")

    return ""

def extract_lab_values(text: str) -> List[dict]:
    """
    Extracts lab values like 'Hemoglobin 13.5 g/dL' from text.
    Returns: [{"analyte": "Hemoglobin", "value": 13.5, "unit": "g/dL"}, ...]
    """
    pattern = r"([A-Za-z][A-Za-z ]{1,30}?)\s+([0-9]+\.?[0-9]*)\s*([a-zA-Z/%^][a-zA-Z0-9/%^.]*)"
    results = []
    for match in re.finditer(pattern, text):
        analyte, value, unit = match.groups()
        try:
            results.append({
                "analyte": analyte.strip(),
                "value":   float(value),
                "unit":    unit.strip(),
            })
        except ValueError:
            continue
    return results

def run_ai_pipeline(category: str, report_type: str, content: bytes, save_path: str) -> dict:
    """
    Runs the full AI pipeline based on file category:
      - image    → OCR → classify → extract lab values
      - document → decode text → classify → extract lab values
      - structured → skip (already parsed by normalizers)
    """
    ai_result = {"ocr_text": None, "classification": None, "lab_values": [], "pipeline": "none"}

    if category == "image" and report_type != "dicom":
        # Step 1: OCR
        raw_text = ocr_image(save_path)
        ai_result["ocr_text"]       = raw_text
        ai_result["pipeline"]       = "ocr → classify → extract"
        # Step 2: Classify
        ai_result["classification"] = classify_text(raw_text[:512]) if raw_text.strip() else None
        # Step 3: Extract lab values
        ai_result["lab_values"]     = extract_lab_values(raw_text)

    elif report_type == "pdf":
        # PDF: extract text (digital or OCR fallback)
        raw_text = extract_text_from_pdf(save_path)
        ai_result["ocr_text"]       = raw_text
        ai_result["pipeline"]       = "pdf_extract → classify → extract"
        ai_result["classification"] = classify_text(raw_text[:512]) if raw_text.strip() else None
        ai_result["lab_values"]     = extract_lab_values(raw_text)

    elif category == "document" and report_type in ("text",):
        # Decode plain text files directly
        try:
            raw_text = content.decode("utf-8", errors="ignore")
        except Exception:
            raw_text = ""
        ai_result["pipeline"]       = "classify → extract"
        ai_result["classification"] = classify_text(raw_text[:512]) if raw_text.strip() else None
        ai_result["lab_values"]     = extract_lab_values(raw_text)

    elif category == "structured":
        ai_result["pipeline"] = "structured (parsed by normalizer)"

    return ai_result

def compute_checksum(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


# ─────────────────────────────────────────────
# Phase 4 — Multi-Agent Routing & Critical Case Flagging
# ─────────────────────────────────────────────

# Keywords that trigger a CRITICAL flag regardless of lab values
CRITICAL_KEYWORDS = [
    "urgent", "critical", "emergency", "stat", "immediate",
    "life-threatening", "severe", "code blue", "cardiac arrest",
]

# Lab value thresholds — values outside range are flagged CRITICAL
# Format: "analyte_lower": (min, max)
CRITICAL_THRESHOLDS: Dict[str, tuple] = {
    "hemoglobin":  (7.0,  20.0),
    "wbc":         (2.0,  30.0),
    "platelets":   (50.0, 1000.0),
    "glucose":     (40.0, 500.0),
    "sodium":      (120.0, 160.0),
    "potassium":   (2.5,  6.5),
    "creatinine":  (0.0,  10.0),
}


def check_critical_keywords(text: str) -> List[str]:
    """Returns list of critical keywords found in text."""
    if not text:
        return []
    lower = text.lower()
    return [kw for kw in CRITICAL_KEYWORDS if kw in lower]


def check_critical_lab_values(lab_values: List[dict]) -> List[dict]:
    """Returns list of lab values that fall outside safe thresholds."""
    flagged = []
    for lv in lab_values:
        analyte_key = lv["analyte"].lower().strip()
        for threshold_key, (lo, hi) in CRITICAL_THRESHOLDS.items():
            if threshold_key in analyte_key:
                if not (lo <= lv["value"] <= hi):
                    flagged.append({
                        **lv,
                        "threshold": {"min": lo, "max": hi},
                        "reason":    f"{lv['analyte']} = {lv['value']} is outside safe range [{lo}, {hi}]",
                    })
    return flagged


# ─── Department Agents ───────────────────────

def lab_agent(record: dict) -> dict:
    """Handles lab reports. Checks lab values for critical thresholds."""
    ai   = record.get("ai", {})
    text = ai.get("ocr_text") or ""
    lab_values     = ai.get("lab_values", [])
    critical_labs  = check_critical_lab_values(lab_values)
    critical_kws   = check_critical_keywords(text)
    is_critical    = bool(critical_labs or critical_kws)
    return {
        "agent":           "LabAgent",
        "department":      "Laboratory",
        "is_critical":     is_critical,
        "critical_labs":   critical_labs,
        "critical_keywords": critical_kws,
        "action":          "ESCALATE to on-call clinician" if is_critical else "Queue for lab review",
        "routed_at":       datetime.utcnow().isoformat(),
    }


def radiology_agent(record: dict) -> dict:
    """Handles radiology reports. Checks OCR text for critical keywords."""
    ai   = record.get("ai", {})
    text = (ai.get("ocr_text") or "") + " " + str(record.get("extracted", {}))
    critical_kws = check_critical_keywords(text)
    is_critical  = bool(critical_kws)
    return {
        "agent":             "RadiologyAgent",
        "department":        "Radiology",
        "is_critical":       is_critical,
        "critical_keywords": critical_kws,
        "action":            "ESCALATE to radiologist on-call" if is_critical else "Queue for radiology review",
        "routed_at":         datetime.utcnow().isoformat(),
    }


def admin_agent(record: dict) -> dict:
    """Handles discharge summaries and documents."""
    ai   = record.get("ai", {})
    text = ai.get("ocr_text") or ""
    critical_kws = check_critical_keywords(text)
    is_critical  = bool(critical_kws)
    return {
        "agent":             "AdminAgent",
        "department":        "Administration",
        "is_critical":       is_critical,
        "critical_keywords": critical_kws,
        "action":            "ESCALATE to department head" if is_critical else "Archive and file",
        "routed_at":         datetime.utcnow().isoformat(),
    }


def review_queue_agent(record: dict) -> dict:
    """Fallback agent for unknown or unclassified reports."""
    return {
        "agent":       "ReviewQueueAgent",
        "department":  "Manual Review Queue",
        "is_critical": False,
        "action":      "Assign to staff for manual triage",
        "routed_at":   datetime.utcnow().isoformat(),
    }


# ─── Router ──────────────────────────────────

def route_report(record: dict) -> dict:
    """
    Routes the record to the correct department agent based on
    report_type and category. Returns the agent's routing result.
    """
    report_type = record.get("report_type", "")
    category    = record.get("category", "")

    # Determine agent from report type / category
    if report_type in ("pdf", "text", "word"):
        # Could be lab, discharge, or referral — check OCR/extracted text
        text = (record.get("ai", {}).get("ocr_text") or "").lower()
        extracted_text = str(record.get("extracted", {})).lower()
        combined = text + " " + extracted_text
        if any(kw in combined for kw in ["lab", "blood", "urine", "hemoglobin", "glucose", "wbc"]):
            routing = lab_agent(record)
        elif any(kw in combined for kw in ["radiology", "xray", "x-ray", "mri", "ct", "scan", "ultrasound"]):
            routing = radiology_agent(record)
        elif any(kw in combined for kw in ["discharge", "summary", "referral", "admission"]):
            routing = admin_agent(record)
        else:
            routing = review_queue_agent(record)

    elif category == "image":
        # Images — check OCR text to decide sub-route
        text = (record.get("ai", {}).get("ocr_text") or "").lower()
        if any(kw in text for kw in ["radiology", "xray", "x-ray", "mri", "ct", "scan"]):
            routing = radiology_agent(record)
        elif any(kw in text for kw in ["lab", "blood", "hemoglobin", "glucose"]):
            routing = lab_agent(record)
        else:
            routing = radiology_agent(record)  # default for images

    elif report_type == "hl7v2":
        routing = lab_agent(record)

    elif report_type in ("fhir_or_json", "fhir_xml"):
        resource = record.get("extracted", {}).get("resource_type", "")
        if resource == "DiagnosticReport":
            routing = lab_agent(record)
        elif resource == "Patient":
            routing = admin_agent(record)
        else:
            routing = review_queue_agent(record)

    elif report_type == "csv":
        routing = lab_agent(record)

    else:
        routing = review_queue_agent(record)

    return routing


# ─────────────────────────────────────────────
# Endpoints
# ─────────────────────────────────────────────

@app.post(
    "/reports/upload",
    summary="Upload any medical report — format auto-detected by extension",
    tags=["Ingestion"],
)
async def upload_report(
    request: Request,
    file: UploadFile = File(...),
    user: str = Depends(authenticate),
):
    """
    Single endpoint for ALL report types. Send any file and the system
    will classify it automatically based on its extension.

    Category breakdown:
      document   → .pdf, .txt, .doc, .docx
      image      → .jpg, .jpeg, .png, .dcm (DICOM)
      structured → .hl7, .json, .xml, .csv
    """

    # 1. Detect format from extension
    ext, category, report_type = detect_format(file.filename)

    # 2. Read content & validate size
    content = await file.read()
    if len(content) == 0:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(content) > MAX_FILE_SIZE_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds 20MB limit. Got {len(content)/1024/1024:.1f}MB."
        )

    # 3. Compute checksum for integrity
    checksum = compute_checksum(content)

    # 4. Format-specific extraction (only for structured types)
    extracted = {}
    if report_type == "hl7v2":
        extracted = normalize_hl7(content)
    elif report_type == "fhir_or_json":
        extracted = normalize_fhir(content)

    # 5. Save file using job_id as filename (prevents collisions)
    job_id = str(uuid.uuid4())
    save_path = os.path.join(UPLOAD_DIR, f"{job_id}{ext}")
    with open(save_path, "wb") as f:
        f.write(content)

    # 5b. Run AI pipeline automatically
    ai_result = run_ai_pipeline(category, report_type, content, save_path)

    # 6. Build & store normalized record
    record = build_record(
        job_id=job_id, filename=file.filename, ext=ext,
        category=category, report_type=report_type, user=user,
        checksum=checksum, size_bytes=len(content), extracted=extracted,
    )
    record["ai"] = ai_result
    record["pipeline_stage"] = "ai_processed"

    # 5c. Route to department agent
    routing = route_report(record)
    record["routing"]        = routing
    record["is_critical"]    = routing.get("is_critical", False)
    record["pipeline_stage"] = "critical" if routing.get("is_critical") else "routed"
    job_store[job_id] = record

    # 7. Audit log
    audit("REPORT_UPLOADED", user, {
        "job_id":      job_id,
        "filename":    file.filename,
        "category":    category,
        "report_type": report_type,
        "size_bytes":  len(content),
        "checksum":    checksum,
        "client_ip":   request.client.host,
    })

    app_logger.info(f"[UPLOAD] job={job_id} | {category} > {report_type} | user={user}")

    return {
        "status":      "success",
        "job_id":      job_id,
        "filename":    file.filename,
        "category":    category,
        "report_type": report_type,
        "size_bytes":  len(content),
        "checksum":    checksum,
        "extracted":   extracted,
        "ai": {
            "pipeline":       ai_result["pipeline"],
            "classification": ai_result["classification"],
            "lab_values":     ai_result["lab_values"],
            "ocr_text":       ai_result["ocr_text"],
        },
        "routing": {
            "agent":             routing.get("agent"),
            "department":        routing.get("department"),
            "is_critical":       routing.get("is_critical"),
            "action":            routing.get("action"),
            "critical_labs":     routing.get("critical_labs", []),
            "critical_keywords": routing.get("critical_keywords", []),
        },
        "message": (
            f"⚠️ CRITICAL — Routed to {routing.get('department')} | Action: {routing.get('action')}"
            if routing.get("is_critical") else
            f"✅ Routed to {routing.get('department')} | Action: {routing.get('action')}"
        ),
    }


@app.get(
    "/reports/status/{job_id}",
    summary="Check processing status of a submitted report",
    tags=["Status"],
)
def check_status(job_id: str, user: str = Depends(authenticate)):
    job = job_store.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")

    audit("STATUS_CHECKED", user, {"job_id": job_id})

    return {
        "job_id":         job["job_id"],
        "status":         job["status"],
        "pipeline_stage": job["pipeline_stage"],
        "is_critical":    job.get("is_critical", False),
        "category":       job["category"],
        "report_type":    job["report_type"],
        "submitted_at":   job["submitted_at"],
        "submitted_by":   job["submitted_by"],
        "routing":        job.get("routing", {}),
    }


@app.get(
    "/reports/all",
    summary="List all ingested reports",
    tags=["Admin"],
)
def list_all_jobs(user: str = Depends(authenticate)):
    return {
        "total": len(job_store),
        "jobs": [
            {
                "job_id":       k,
                "filename":     v["original_name"],
                "category":     v["category"],
                "report_type":  v["report_type"],
                "status":       v["status"],
                "submitted_at": v["submitted_at"],
            }
            for k, v in job_store.items()
        ]
    }

# ─────────────────────────────────────────────
# Phase 4 — Flagged Reports Endpoint
# ─────────────────────────────────────────────

@app.get(
    "/reports/flagged",
    summary="List all CRITICAL flagged reports",
    tags=["Admin"],
)
def list_flagged_jobs(user: str = Depends(authenticate)):
    flagged = [
        {
            "job_id":      k,
            "filename":    v["original_name"],
            "category":    v["category"],
            "report_type": v["report_type"],
            "department":  v.get("routing", {}).get("department"),
            "action":      v.get("routing", {}).get("action"),
            "submitted_at": v["submitted_at"],
        }
        for k, v in job_store.items()
        if v.get("is_critical", False)
    ]
    return {"total_critical": len(flagged), "flagged_jobs": flagged}


@app.get(
    "/reports/stats",
    summary="Dashboard statistics",
    tags=["Admin"],
)
def get_stats(user: str = Depends(authenticate)):
    total      = len(job_store)
    critical   = sum(1 for v in job_store.values() if v.get("is_critical", False))
    by_dept: Dict[str, int] = {}
    by_type: Dict[str, int] = {}
    by_stage: Dict[str, int] = {}
    for v in job_store.values():
        dept  = v.get("routing", {}).get("department", "Unknown")
        rtype = v.get("report_type", "unknown")
        stage = v.get("pipeline_stage", "unknown")
        by_dept[dept]   = by_dept.get(dept, 0) + 1
        by_type[rtype]  = by_type.get(rtype, 0) + 1
        by_stage[stage] = by_stage.get(stage, 0) + 1
    return {
        "total":       total,
        "critical":    critical,
        "normal":      total - critical,
        "by_dept":     by_dept,
        "by_type":     by_type,
        "by_stage":    by_stage,
    }


# --- AI Endpoints ---

@app.post("/ai/classify-text", tags=["AI"])
def classify_text_endpoint(payload: dict = Body(...), user: str = Depends(authenticate)):
    text = payload.get("text", "")
    if not text:
        raise HTTPException(status_code=400, detail="Missing 'text' in payload")
    result = classify_text(text)
    return {"classification": result}

@app.post("/ai/ocr-image", tags=["AI"])
async def ocr_image_endpoint(file: UploadFile = File(...), user: str = Depends(authenticate)):
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in [".jpg", ".jpeg", ".png", ".bmp", ".tiff"]:
        raise HTTPException(status_code=400, detail=f"Unsupported image type: {ext}")
    temp_path = os.path.join(UPLOAD_DIR, f"temp_{file.filename}")
    contents = await file.read()
    with open(temp_path, "wb") as buffer:
        buffer.write(contents)
    try:
        raw_text = ocr_image(temp_path)
        lab_values = extract_lab_values(raw_text)
        classification = classify_text(raw_text[:512]) if raw_text.strip() else None
    finally:
        os.remove(temp_path)
    return {
        "ocr_text":       raw_text,
        "classification": classification,
        "lab_values":     lab_values,
    }
