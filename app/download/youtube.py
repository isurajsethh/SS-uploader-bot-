import asyncio
from pathlib import Path
import time
from app.download.base import DownloadProgress, ProgressCallback
from app.models import Asset
from app.utils.log import get_logger
from app.utils.sanitize import sanitize_filename


async def download_youtube(
    asset: Asset,
    download_dir: Path,
    progress_cb: ProgressCallback | None = None,
) -> Path:
    """Download YouTube video via yt-dlp with android/web player fallback and progress hooks."""
    log = get_logger("ss_uploader.youtube", job_id=asset.id)
    stem = sanitize_filename(f"{asset.seq_no:03d}_{asset.title}", max_len=85)
    out_template = str(download_dir / f"{stem}.%(ext)s")
    expected_mp4 = download_dir / f"{stem}.mp4"

    cmd = [
        "yt-dlp",
        "--extractor-args", "youtube:player_client=android,web",
        "--user-agent", "com.google.android.youtube/19.29.37 (Linux; U; Android 13) gzip",
        "-f", "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720][ext=mp4]/best",
        "--merge-output-format", "mp4",
        "--continue",
        "--no-playlist",
        "--retries", "3",
        "--fragment-retries", "3",
        "--newline",
        "--progress-template", "PROG:%(progress.downloaded_bytes)s:%(progress.total_bytes)s:%(progress.speed)s:%(progress.eta)s",
        "-o", out_template,
        asset.url,
    ]

    log.info(f"Starting YouTube download: {asset.url}")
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
    if rc != 0:
        tail = " | ".join(output_lines[-4:])
        raise RuntimeError(f"yt-dlp exited with {rc}: {tail}")

    if expected_mp4.exists():
        return expected_mp4

    matches = sorted(download_dir.glob(f"{stem}.*"))
    if not matches:
        raise FileNotFoundError(f"Downloaded YouTube file not found for {stem}")
    return matches[0]
