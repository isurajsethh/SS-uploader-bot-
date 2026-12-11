import asyncio
from pathlib import Path
import re
import shutil
import time
from urllib.parse import parse_qs, urljoin, urlparse
import httpx
from app.download.base import (
    DownloadProgress,
    L1OnlyDrmError,
    ProgressCallback,
    TokenExpiredError,
    is_token_expired_response,
)
from app.download.drm import (
    acquire_widevine_keys,
    extract_pssh_from_init_mp4,
    write_l1_android_frida_guide,
)
from app.models import Asset
from app.utils.log import get_logger
from app.utils.sanitize import unique_path

AES_KEY_RE = re.compile(r'#EXT-X-KEY:METHOD=AES-128,URI="([^"]+)"')
PSSH_URI_RE = re.compile(r'URI="data:text/plain;base64,([^"]+)"')
MAP_URI_RE = re.compile(r'#EXT-X-MAP:URI="([^"]+)"')
STREAM_INF_RE = re.compile(r"#EXT-X-STREAM-INF:[^\n]*\n([^#\s][^\n]*)")


def _extract_auth_headers(url: str) -> dict[str, str]:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    token = qs.get("usertoken", [""])[0]
    headers = {
        "User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/124.0 Mobile Safari/537.36",
        "Referer": f"{parsed.scheme}://{parsed.netloc}/",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
        headers["usertoken"] = token
    return headers


async def _fetch_text(client: httpx.AsyncClient, url: str, headers: dict[str, str]) -> str:
    resp = await client.get(url, headers=headers)
    preview = resp.text[:600]
    if is_token_expired_response(resp.status_code, resp.headers.get("content-type", ""), preview):
        raise TokenExpiredError(f"M3U8 auth expired ({resp.status_code})")
    resp.raise_for_status()
    return resp.text


async def _run_subprocess(cmd: list[str], progress_cb: ProgressCallback | None, asset: Asset) -> None:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    start = time.monotonic()
    while proc.returncode is None:
        if progress_cb:
            elapsed = max(0.1, time.monotonic() - start)
            progress_cb(
                DownloadProgress(
                    asset=asset,
                    downloaded_bytes=int(elapsed * 512 * 1024),
                    total_bytes=0,
                    speed_bps=512 * 1024,
                    eta_seconds=None,
                )
            )
        try:
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except asyncio.TimeoutError:
            continue

    if proc.returncode != 0:
        err_bytes = await proc.stderr.read() if proc.stderr else b""
        err_msg = err_bytes.decode("utf-8", errors="replace")[-600:]
        raise RuntimeError(f"Command failed ({proc.returncode}): {err_msg}")


async def download_hls(
    asset: Asset,
    download_dir: Path,
    wvd_path: Path,
    timeout: float = 30.0,
    progress_cb: ProgressCallback | None = None,
) -> Path:
    """Download HLS/DRM stream following strict 3-step escalation order."""
    log = get_logger("ss_uploader.hls", job_id=asset.id)
    headers = _extract_auth_headers(asset.url)
    out_mp4 = unique_path(download_dir, f"{asset.seq_no:03d}_{asset.title}", ".mp4")
    work_dir = download_dir / f"work_{asset.id}"
    work_dir.mkdir(parents=True, exist_ok=True)

    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            manifest_url = asset.url
            m3u8_text = await _fetch_text(client, manifest_url, headers)

            variants = STREAM_INF_RE.findall(m3u8_text)
            if variants:
                manifest_url = urljoin(manifest_url, variants[-1].strip())
                m3u8_text = await _fetch_text(client, manifest_url, headers)

            header_str = "".join(f"{k}: {v}\r\n" for k, v in headers.items())

            aes_match = AES_KEY_RE.search(m3u8_text)
            is_sample_aes = "SAMPLE-AES" in m3u8_text or "#EXT-X-SESSION-KEY" in m3u8_text

            if aes_match and not is_sample_aes:
                key_uri = urljoin(manifest_url, aes_match.group(1))
                key_resp = await client.get(key_uri, headers=headers)
                if is_token_expired_response(
                    key_resp.status_code,
                    key_resp.headers.get("content-type", ""),
                    key_resp.text[:300] if len(key_resp.content) > 64 else "",
                ):
                    raise TokenExpiredError("AES-128 key endpoint returned 401/403")
                key_resp.raise_for_status()
                key_hex = key_resp.content.hex()
                log.info("HLS Step 1: AES-128 key fetched, remuxing via ffmpeg")
                cmd = [
                    "ffmpeg", "-y", "-loglevel", "error",
                    "-headers", header_str,
                    "-decryption_key", key_hex,
                    "-i", manifest_url,
                    "-c", "copy", "-bsf:a", "aac_adtstoasc",
                    str(out_mp4),
                ]
                await _run_subprocess(cmd, progress_cb, asset)
                return out_mp4

            if not is_sample_aes and "edef8ba9-79d6-4ace-a3c8-27dcd51d21ed" not in m3u8_text.lower():
                log.info("HLS Step 1: Plain/METHOD=NONE stream, remuxing via ffmpeg")
                cmd = [
                    "ffmpeg", "-y", "-loglevel", "error",
                    "-headers", header_str,
                    "-i", manifest_url,
                    "-c", "copy", "-bsf:a", "aac_adtstoasc",
                    str(out_mp4),
                ]
                await _run_subprocess(cmd, progress_cb, asset)
                return out_mp4

            log.info("HLS Step 2: Widevine DRM detected, extracting PSSH")
            pssh_b64: str | None = None
            pssh_match = PSSH_URI_RE.search(m3u8_text)
            if pssh_match:
                pssh_b64 = pssh_match.group(1)
            else:
                map_match = MAP_URI_RE.search(m3u8_text)
                if map_match:
                    init_url = urljoin(manifest_url, map_match.group(1))
                    init_resp = await client.get(init_url, headers=headers)
                    init_resp.raise_for_status()
                    pssh_b64 = extract_pssh_from_init_mp4(init_resp.content)

            if not pssh_b64:
                raise RuntimeError("Widevine stream detected but no PSSH box found in manifest or init segment")

            parsed = urlparse(manifest_url)
            license_url = (
                f"{parsed.scheme}://{parsed.netloc}/wv-license?{parsed.query}"
                if parsed.query
                else f"{parsed.scheme}://{parsed.netloc}/wv-license"
            )
            keys_txt = work_dir / "keys.txt"

            try:
                pairs = await acquire_widevine_keys(
                    pssh_b64=pssh_b64,
                    license_url=license_url,
                    wvd_path=wvd_path,
                    headers=headers,
                    keys_txt_path=keys_txt,
                    timeout=timeout,
                    job_id=asset.id,
                )
            except L1OnlyDrmError:
                guide_path = download_dir / f"{asset.seq_no:03d}_L1_CDM_GUIDE.md"
                write_l1_android_frida_guide(guide_path, asset.title, asset.url)
                raise

            raw_enc = work_dir / "encrypted.mp4"
            ytdlp_cmd = [
                "yt-dlp",
                "--allow-unplayable-format",
                "--no-part",
                "--add-header", f"User-Agent:{headers['User-Agent']}",
                "-o", str(raw_enc),
                manifest_url,
            ]
            await _run_subprocess(ytdlp_cmd, progress_cb, asset)

            _, content_key_hex = pairs[0]
            dec_cmd = [
                "ffmpeg", "-y", "-loglevel", "error",
                "-decryption_key", content_key_hex,
                "-i", str(raw_enc),
                "-c", "copy",
                str(out_mp4),
            ]
            await _run_subprocess(dec_cmd, progress_cb, asset)
            return out_mp4
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
