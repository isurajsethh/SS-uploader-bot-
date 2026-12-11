from collections.abc import Callable
from dataclasses import dataclass
from app.models import Asset


class TokenExpiredError(Exception):
    """Raised when pre-signed URL usertoken returns 401/403 with HTML body."""


class L1OnlyDrmError(Exception):
    """Raised when Widevine license requires hardware L1 / HDCP."""


@dataclass
class DownloadProgress:
    asset: Asset
    downloaded_bytes: int
    total_bytes: int
    speed_bps: float
    eta_seconds: float | None


ProgressCallback = Callable[[DownloadProgress], None]


def is_token_expired_response(status_code: int, content_type: str, body_preview: str) -> bool:
    if status_code not in (401, 403):
        return False
    ct = (content_type or "").lower()
    body = (body_preview or "").lstrip().lower()
    if "text/html" in ct or body.startswith("<!doctype") or body.startswith("<html"):
        return True
    if "expired" in body or "invalid token" in body or "unauthorized" in body:
        return True
    return True
