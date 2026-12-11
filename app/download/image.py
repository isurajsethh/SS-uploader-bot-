from pathlib import Path
import time
import httpx
from app.download.base import (
    DownloadProgress,
    ProgressCallback,
    TokenExpiredError,
    is_token_expired_response,
)
from app.models import Asset
from app.utils.sanitize import unique_path

MIME_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}


async def download_image(
    asset: Asset,
    download_dir: Path,
    timeout: float = 30.0,
    progress_cb: ProgressCallback | None = None,
) -> Path:
    """Download image with content-type validation and enforced extension."""
    start = time.monotonic()
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        resp = await client.get(asset.url)
        ct = resp.headers.get("content-type", "").split(";")[0].strip().lower()
        if is_token_expired_response(resp.status_code, ct, resp.text[:300] if "text" in ct else ""):
            raise TokenExpiredError(f"Image token expired ({resp.status_code})")
        resp.raise_for_status()

        if ct not in MIME_EXT:
            raise ValueError(f"Unexpected image content-type: {ct}")

        ext = MIME_EXT[ct]
        dest = unique_path(download_dir, f"{asset.seq_no:03d}_{asset.title}", ext)
        data = resp.content
        dest.write_bytes(data)

        if progress_cb:
            elapsed = max(0.05, time.monotonic() - start)
            progress_cb(
                DownloadProgress(
                    asset=asset,
                    downloaded_bytes=len(data),
                    total_bytes=len(data),
                    speed_bps=len(data) / elapsed,
                    eta_seconds=0.0,
                )
            )
        return dest
