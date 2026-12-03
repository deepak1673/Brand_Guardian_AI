"""Receiving and validating uploaded video files."""
import asyncio
import json
import logging
import os
import shutil
import subprocess
import tempfile

from fastapi import HTTPException, Request

from backend.src.services.video_indexer import MAX_VIDEO_SECONDS

logger = logging.getLogger("api-uploads")

MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_MB", "100")) * 1024 * 1024
# Stays below the ingress request timeout (about 4 minutes)
UPLOAD_TIMEOUT_SECONDS = 230
TOO_LARGE = f"The file is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB."


async def save_upload(request: Request) -> str:
    """Streams the raw request body to a temp file and returns its path."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail=TOO_LARGE)

    handle, path = tempfile.mkstemp(prefix="upload_", suffix=".mp4")

    async def receive():
        size = 0
        with os.fdopen(handle, "wb") as out:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail=TOO_LARGE)
                out.write(chunk)

    try:
        await asyncio.wait_for(receive(), UPLOAD_TIMEOUT_SECONDS)
        check_video(path)
    except asyncio.TimeoutError:
        os.remove(path)
        raise HTTPException(status_code=408, detail="The upload took too long. Try a smaller file.")
    except BaseException:
        os.remove(path)
        raise
    return path


def check_video(path: str):
    """Rejects files that are not videos or are too long. Needs ffprobe."""
    if not shutil.which("ffprobe"):
        logger.warning("ffprobe not found; skipping video validation")
        return
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-protocol_whitelist", "file",
         "-select_streams", "v:0", "-show_entries", "stream=codec_type:format=duration,format_name",
         "-of", "json", path],
        capture_output=True, text=True, timeout=60,
    )
    try:
        info = json.loads(probe.stdout)
        # Only real container formats; playlist formats could reference other files
        formats = set(info["format"]["format_name"].split(","))
        allowed = formats & {"mp4", "mov", "webm", "matroska", "avi"}
        duration = float(info["format"]["duration"])
        if probe.returncode != 0 or not info["streams"] or not allowed:
            raise ValueError
    except (ValueError, KeyError):
        raise HTTPException(status_code=400, detail="Please upload a video file (MP4, MOV, WebM, MKV or AVI).")
    if duration > MAX_VIDEO_SECONDS:
        raise HTTPException(status_code=400, detail=f"The video is longer than {MAX_VIDEO_SECONDS // 60} minutes.")
