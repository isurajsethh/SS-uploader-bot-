import asyncio
from pathlib import Path
import time
from app.download.base import DownloadProgress, ProgressCallback
from app.models import Asset
from app.utils.log import get_logger
from app.utils.sanitize import sanitize_filename


async def _run_ytdlp(cmd: list[str], asset: Asset, progress_cb: ProgressCallback | None) -> tuple[int, list[str]]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    last_emit = 0.0
    output_lines: list[str] = []
    assert proc.stdout is not None
    while True:
        raw = await proc.stdout.readline()
        if not raw:
            break
        line = raw.decode("utf-8", errors="replace").strip()
        if line:
            output_lines.append(line)
        if line.startswith("PROG:") and progress_cb:
            now = time.monotonic()
            if now - last_emit >= 1.5:
                last_emit = now
                parts = line.split(":")
                if len(parts) >= 5:
                    dl = int(float(parts[1])) if parts[1].replace(".", "", 1).isdigit() else 0
                    tot = int(float(parts[2])) if parts[2].replace(".", "", 1).isdigit() else 0
                    spd = float(parts[3]) if parts[3].replace(".", "", 1).isdigit() else 0.0
                    eta = float(parts[4]) if parts[4].replace(".", "", 1).isdigit() else None
                    progress_cb(DownloadProgress(asset=asset, downloaded_bytes=dl, total_bytes=tot, speed_bps=spd, eta_seconds=eta))
    rc = await proc.wait()
    return rc, output_lines


async def download_youtube(
    asset: Asset,
    download_dir: Path,
    progress_cb: ProgressCallback | None = None,
) -> Path:
    """Download YouTube video via yt-dlp with multi-client fallback and progress hooks."""
    log = get_logger("ss_uploader.youtube", job_id=asset.id)
    stem = sanitize_filename(f"{asset.seq_no:03d}_{asset.title}", max_len=85)
    out_template = str(download_dir / f"{stem}.%(ext)s")
    expected_mp4 = download_dir / f"{stem}.mp4"

    clients = ["android_vr", "web", "ios"]
    last_tail = ""
    last_rc = 1

    for client_name in clients:
        cmd = [
            "yt-dlp",
            "--extractor-args", f"youtube:player_client={client_name}",
            "-f", "best[height<=720][ext=mp4]/bestvideo[height<=720]+bestaudio/best",
            "--merge-output-format", "mp4",
            "--no-playlist",
            "--retries", "2",
            "--fragment-retries", "2",
            "--socket-timeout", "20",
            "--newline",
            "--progress-template", "PROG:%(progress.downloaded_bytes)s:%(progress.total_bytes)s:%(progress.speed)s:%(progress.eta)s",
            "-o", out_template,
            asset.url,
        ]
        log.info(f"YouTube attempt ({client_name}): {asset.url}")
        rc, lines = await _run_ytdlp(cmd, asset, progress_cb)
        last_rc = rc
        last_tail = " | ".join(lines[-3:]) if lines else "no output"
        if rc == 0:
            break

    if last_rc != 0:
        raise RuntimeError(f"yt-dlp exited with {last_rc}: {last_tail[:220]}")

    if expected_mp4.exists():
        return expected_mp4

    matches = sorted(download_dir.glob(f"{stem}.*"))
    if not matches:
        raise FileNotFoundError(f"Downloaded YouTube file not found for {stem}")
    return matches[0]
