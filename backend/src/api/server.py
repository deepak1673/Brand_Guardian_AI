import uuid        # Generate unique session IDs
import logging     # Application logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
# ↑ FastAPI = modern web framework (like Flask but faster)
# ↑ HTTPException = handles errors with proper HTTP status codes

from pydantic import BaseModel  
# ↑ Pydantic = data validation library (ensures API requests have correct format)

from typing import List, Optional  
# ↑ Type hints for better code clarity and auto-completion


# ========== STEP 1: LOAD ENVIRONMENT VARIABLES ==========
# CRITICAL: Must happen BEFORE importing modules that need env vars
from dotenv import load_dotenv
load_dotenv(override=True)  
# Reads .env file and sets environment variables
# override=True = .env values replace system environment variables
# Example .env contents:
#   AZURE_SEARCH_KEY=abc123
#   APPLICATIONINSIGHTS_CONNECTION_STRING=InstrumentationKey=...


# ========== STEP 2: INITIALIZE TELEMETRY ==========
from backend.src.api.telemetry import setup_telemetry
setup_telemetry()  
# ☝️ "Activates the sensors" - starts tracking all API activity
# Must happen AFTER load_dotenv() but BEFORE creating FastAPI app


# ========== STEP 3: IMPORT WORKFLOW GRAPH ==========
from backend.src.graph.workflow import app as compliance_graph
# Imports your LangGraph workflow (Indexer → Auditor)
# Renamed to 'compliance_graph' to avoid confusion with FastAPI's 'app'


from backend.src.api.limits import RateLimiter, canonical_youtube_url
from backend.src.api.uploads import save_upload


# ========== STEP 4: CONFIGURE LOGGING ==========
logging.basicConfig(level=logging.INFO)  
# Sets default log level (INFO = important events, not debug spam)

logger = logging.getLogger("api-server")  
# Creates named logger for this module


# ========== STEP 5: CREATE FASTAPI APPLICATION ==========
app = FastAPI(
    # Metadata for auto-generated API documentation (Swagger UI)
    title="Brand Violation Checker",
    description="API for auditing video content against brand compliance rules.",
    version="1.0.0"
)
# FastAPI automatically creates:
# - Interactive docs at http://localhost:8000/docs
# - OpenAPI schema at http://localhost:8000/openapi.json


# Browsers may call the API only from these origins (comma separated)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in os.getenv("ALLOWED_ORIGINS", "").split(",") if o.strip()],
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


# ========== STEP 6: DEFINE DATA MODELS (PYDANTIC) ==========

# --- REQUEST MODEL ---
class AuditRequest(BaseModel):
    """
    Defines the expected structure of incoming API requests.
    
    Pydantic validates that:
    - The request contains a 'video_url' field
    - The value is a string (not int, list, etc.)
    
    Example valid request:
    {
        "video_url": "https://youtu.be/abc123"
    }
    
    Example invalid request (raises 422 error):
    {
        "video_url": 12345  ← Not a string!
    }
    """
    video_url: str  # Required string field


# --- NESTED MODEL ---
class ComplianceIssue(BaseModel):
    """
    Defines the structure of a single compliance violation.
    
    Used inside AuditResponse to represent each violation found.
    """
    category: str      # Example: "Misleading Claims"
    severity: str      # Example: "CRITICAL"
    description: str   # Example: "Absolute guarantee detected at 00:32"


# --- RESPONSE MODEL ---
class AuditResponse(BaseModel):
    """
    Defines the structure of API responses.
    
    FastAPI uses this to:
    1. Validate the response before sending (catches bugs)
    2. Auto-generate API documentation (shows users what to expect)
    3. Provide type hints for frontend developers
    
    Example response:
    {
        "session_id": "ce6c43bb-c71a-4f16-a377-8b493502fee2",
        "video_id": "vid_ce6c43bb",
        "status": "FAIL",
        "final_report": "Video contains 2 critical violations...",
        "compliance_results": [
            {
                "category": "Misleading Claims",
                "severity": "CRITICAL",
                "description": "Absolute guarantee at 00:32"
            }
        ]
    }
    """
    session_id: str                           # Unique audit session ID
    video_id: str                             # Shortened video identifier
    status: str                               # PASS or FAIL
    final_report: str                         # AI-generated summary
    compliance_results: List[ComplianceIssue] # List of violations (can be empty)


# ========== STEP 7: DEFINE AUDIT ENDPOINTS ==========
# Audits take minutes, longer than cloud HTTP timeouts, so they run as jobs:
# POST /audit returns a job id, GET /audit/{job_id} is polled for the result.
# Jobs live in memory, so the app must run as a single replica.

class JobResponse(BaseModel):
    job_id: str
    state: str                                # queued | running | done | error
    result: Optional[AuditResponse] = None
    error: Optional[str] = None


MAX_PENDING_JOBS = 5
JOB_TTL_SECONDS = 3600

jobs = {}
jobs_lock = threading.Lock()
executor = ThreadPoolExecutor(max_workers=1)
limiter = RateLimiter()


def run_audit(job_id: str, video_url: str, file_path: Optional[str] = None):
    jobs[job_id]["state"] = "running"
    video_id_short = f"vid_{job_id[:8]}"
    try:
        final_state = compliance_graph.invoke({
            "video_url": video_url,
            "local_file_path": file_path,
            "video_id": video_id_short,
            "compliance_results": [],
            "errors": []
        })
        result = AuditResponse(
            session_id=job_id,
            video_id=final_state.get("video_id"),
            status=final_state.get("final_status", "UNKNOWN"),
            final_report=final_state.get("final_report", "No report generated."),
            compliance_results=final_state.get("compliance_results", [])
        )
        jobs[job_id].update(state="done", result=result, finished=time.time())
    except Exception:
        # Details go to the logs only; the public API does not expose them
        logger.exception(f"Audit Failed (Session: {job_id})")
        jobs[job_id].update(state="error", error="Audit failed. Please try again.",
                            finished=time.time())


def client_ip(request: Request) -> str:
    # The ingress appends the real client address as the last X-Forwarded-For entry
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


@app.post("/audit", response_model=JobResponse, status_code=202)
def start_audit(body: AuditRequest, request: Request):
    video_url = canonical_youtube_url(body.video_url)
    if not video_url:
        raise HTTPException(status_code=400, detail="Please provide a valid YouTube video URL.")

    return queue_job(request, video_url)


# Limits how many uploads can be written to disk at the same time
upload_slots = threading.BoundedSemaphore(2)


@app.post("/audit/upload", response_model=JobResponse, status_code=202)
async def start_upload_audit(request: Request):
    """The request body is the raw video file."""
    if not upload_slots.acquire(blocking=False):
        raise HTTPException(status_code=429, detail="The server is busy. Try again in a few minutes.")
    try:
        path = await save_upload(request)
    finally:
        upload_slots.release()
    try:
        return await run_in_threadpool(queue_job, request, "uploaded file", path)
    except BaseException:
        os.remove(path)
        raise


def queue_job(request: Request, video_url: str, file_path: Optional[str] = None) -> JobResponse:
    """Applies the queue and rate limits, then starts the audit in the background."""
    with jobs_lock:
        now = time.time()
        for key in [k for k, j in jobs.items() if now - j.get("finished", now) > JOB_TTL_SECONDS]:
            del jobs[key]
        if sum(j["state"] in ("queued", "running") for j in jobs.values()) >= MAX_PENDING_JOBS:
            raise HTTPException(status_code=429, detail="The server is busy. Try again in a few minutes.")
        refusal = limiter.check_and_record(client_ip(request))
        if refusal:
            raise HTTPException(status_code=429, detail=refusal)
        job_id = str(uuid.uuid4())
        jobs[job_id] = {"state": "queued"}

    logger.info(f"Received Audit Request: {video_url} (Session: {job_id})")
    executor.submit(run_audit, job_id, video_url, file_path)
    return JobResponse(job_id=job_id, state="queued")


@app.get("/audit/{job_id}", response_model=JobResponse)
def get_audit(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Audit not found. It may have expired or the server restarted.")
    return JobResponse(job_id=job_id, state=job["state"],
                       result=job.get("result"), error=job.get("error"))


# ========== STEP 8: HEALTH CHECK ENDPOINT ==========
@app.get("/health")
# ↑ GET request at http://localhost:8000/health
def health_check():
    """
    Simple endpoint to verify the API is running.
    
    Used by:
    - Load balancers (to check if server is alive)
    - Monitoring systems (uptime checks)
    - Developers (quick test that server started)
    
    Example usage:
    curl http://localhost:8000/health
    
    Response:
    {
        "status": "healthy",
        "service": "Brand Guardian AI"
    }
    """
    return {"status": "healthy", "service": "Brand Guardian AI"}
    # FastAPI automatically converts dict to JSON response
