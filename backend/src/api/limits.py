"""URL validation and rate limiting for the public API."""
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

from azure.core.exceptions import ResourceExistsError, ResourceNotFoundError
from azure.storage.blob import BlobServiceClient

logger = logging.getLogger("api-limits")

PER_IP_PER_HOUR = int(os.getenv("RATE_LIMIT_PER_IP_PER_HOUR", "3"))
PER_DAY = int(os.getenv("RATE_LIMIT_PER_DAY", "20"))


def canonical_youtube_url(url: str):
    """Returns a clean single-video YouTube URL, or None if the input is not one."""
    try:
        parts = urlparse(url.strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    video_id = None
    if host == "youtu.be":
        video_id = parts.path.strip("/")
    elif host in ("youtube.com", "www.youtube.com", "m.youtube.com"):
        if parts.path == "/watch":
            video_id = parse_qs(parts.query).get("v", [None])[0]
        elif parts.path.startswith("/shorts/"):
            video_id = parts.path.split("/")[2]
    if not video_id or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        return None
    return f"https://www.youtube.com/watch?v={video_id}"


class RateLimiter:
    """
    Per-IP hourly limit (in memory) and a global daily limit. The daily count is
    kept in Blob Storage so it survives restarts. Assumes a single replica.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._hits = {}
        self._day = {"date": "", "count": 0}
        self._blob = None
        conn = os.getenv("AZURE_STORAGE_CONNECTION_STRING")
        if conn:
            self._blob = BlobServiceClient.from_connection_string(conn).get_blob_client(
                "app-state", "daily-audit-count.json"
            )

    def _load(self):
        if not self._blob:
            return self._day
        try:
            return json.loads(self._blob.download_blob().readall())
        except ResourceNotFoundError:
            return {"date": "", "count": 0}

    def _save(self, day):
        self._day = day
        if not self._blob:
            return
        service = BlobServiceClient.from_connection_string(
            os.getenv("AZURE_STORAGE_CONNECTION_STRING")
        )
        try:
            service.create_container("app-state")
        except ResourceExistsError:
            pass
        self._blob.upload_blob(json.dumps(day), overwrite=True)

    def check_and_record(self, ip: str):
        """Returns None if allowed, otherwise the reason for refusal."""
        with self._lock:
            now = time.time()
            self._hits = {
                k: [t for t in v if now - t < 3600]
                for k, v in self._hits.items()
                if v and now - v[-1] < 3600
            }
            recent = self._hits.get(ip, [])
            if len(recent) >= PER_IP_PER_HOUR:
                return f"Limit of {PER_IP_PER_HOUR} audits per hour reached. Try again later."
            today = datetime.now(timezone.utc).date().isoformat()
            day = self._load()
            count = day["count"] if day.get("date") == today else 0
            if count >= PER_DAY:
                return "The daily audit limit for this demo has been reached. Try again tomorrow."
            self._save({"date": today, "count": count + 1})
            self._hits[ip] = recent + [now]
            return None
