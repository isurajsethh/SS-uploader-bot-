import asyncio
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
from app.utils.log import get_logger
from app.utils.sanitize import unique_path


class RateLimitedError(Exception):
    """Raised when server returns HTTP 429 Too Many Requests."""


async def _qpdf_decrypt_and_verify(src: Path, dst: Path) -> bool:
    proc = await asyncio.create_subprocess_exec(
        "qpdf", "--decrypt", str(src), str(dst),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    await proc.wait()
    return proc.returncode == 0 and dst.exists() and dst.stat().st_size > 100


async def _stream_to_file(
    url: str,
    dest: Path,
    timeout: float,
    asset: Asset,
    progress_cb: ProgressCallback | None,
) -> None:
    existing = dest.stat().st_size if dest.exists() else 0
    headers = {"Range": f"bytes={existing}-"} if existing > 0 else {}

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        async with client.stream("GET", url, headers=headers) as resp:
            if resp.status_code == 416 and existing > 0:
                return
            if resp.status_code == 429:
                retry_after = resp.headers.get("retry-after", "10").strip()
                wait_sec = float(retry_after) if retry_after.isdigit() else 10.0
                await asyncio.sleep(min(wait_sec, 30.0))
                raise RateLimitedError("429 Too Many Requests on PDF endpoint")

            ct = resp.headers.get("content-type", "")
            if resp.status_code in (401, 403):
                body = (await resp.aread()).decode("utf-8", errors="replace")[:500]
                if is_token_expired_response(resp.status_code, ct, body):
                    raise TokenExpiredError(f"PDF token expired ({resp.status_code})")
                resp.raise_for_status()

            resp.raise_for_status()
            mode = "ab" if resp.status_code == 206 else "wb"
            base_offset = existing if resp.status_code == 206 else 0
            content_len = int(resp.headers.get("content-length") or 0)
            total = base_offset + content_len if content_len > 0 else 0

            downloaded = base_offset
            start = time.monotonic()
            last_emit = 0.0
            first_chunk_checked = False

            with open(dest, mode) as f:
                async for chunk in resp.aiter_bytes(chunk_size=65536):
                    if not first_chunk_checked:
                        first_chunk_checked = True
                        head_txt = chunk[:300].decode("utf-8", errors="ignore").lstrip().lower()
                        if head_txt.startswith("<!doctype") or head_txt.startswith("<html"):
                            raise TokenExpiredError("PDF endpoint returned HTML error page")
                    f.write(chunk)
                    downloaded += len(chunk)
                    if progress_cb:
                        now = time.monotonic()
                        if now - last_emit >= 1.2:
                            last_emit = now
                            elapsed = max(0.1, now - start)
                            speed = (downloaded - base_offset) / elapsed
                            eta = ((total - downloaded) / speed) if (total > downloaded and speed > 0) else None
                            progress_cb(DownloadProgress(asset=asset, downloaded_bytes=downloaded, total_bytes=total, speed_bps=speed, eta_seconds=eta))


async def download_pdf(
    asset: Asset,
    download_dir: Path,
    timeout: float = 30.0,
    progress_cb: ProgressCallback | None = None,
) -> Path:
    """Download PDF with full query string, Range resume, 429 cooldown, and qpdf verify."""
    log = get_logger("ss_uploader.pdf", job_id=asset.id)
    raw_pdf = unique_path(download_dir, f"raw_{asset.seq_no:03d}_{asset.title}", ".pdf")
    clean_pdf = unique_path(download_dir, f"{asset.seq_no:03d}_{asset.title}", ".pdf")

    try:
        for attempt in range(2):
            await _stream_to_file(asset.url, raw_pdf, timeout, asset, progress_cb)
            if await _qpdf_decrypt_and_verify(raw_pdf, clean_pdf):
                return clean_pdf
            log.warning(f"Corrupt/encrypted PDF on pass {attempt + 1}, re-downloading cleanly")
            raw_pdf.unlink(missing_ok=True)
            clean_pdf.unlink(missing_ok=True)
        raise RuntimeError("PDF failed qpdf integrity check after re-download")
    finally:
        raw_pdf.unlink(missing_ok=True)
