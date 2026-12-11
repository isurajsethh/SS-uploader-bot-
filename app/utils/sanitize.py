from pathlib import Path
import re

INVALID_CHARS_RE = re.compile(r'[/\\:*?"<>|\x00-\x1f]+')


def sanitize_filename(name: str, max_len: int = 95, fallback: str = "file") -> str:
    """Sanitize filename for Linux/Render filesystem with max 95 chars."""
    cleaned = INVALID_CHARS_RE.sub("_", (name or "").strip())
    cleaned = re.sub(r"\s+", "_", cleaned).strip("._ ")
    if not cleaned:
        cleaned = fallback
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip("._ ")
    return cleaned or fallback


def unique_path(directory: Path, stem: str, ext: str) -> Path:
    """Return non-colliding file path in directory, appending _1, _2 if needed."""
    directory.mkdir(parents=True, exist_ok=True)
    clean_stem = sanitize_filename(stem, max_len=90)
    clean_ext = ext if ext.startswith(".") else f".{ext}" if ext else ""
    candidate = directory / f"{clean_stem}{clean_ext}"
    counter = 1
    while candidate.exists():
        candidate = directory / f"{clean_stem}_{counter}{clean_ext}"
        counter += 1
    return candidate


def format_bytes(num_bytes: float) -> str:
    if num_bytes < 0:
        num_bytes = 0
    mb = num_bytes / (1024 * 1024)
    if mb >= 1024:
        return f"{mb / 1024:.2f} GB"
    return f"{mb:.1f} MB"


def format_eta(seconds: float | None) -> str:
    if seconds is None or seconds < 0 or seconds > 86400 * 7:
        return "--m --s"
    sec = int(seconds)
    mins, rem = divmod(sec, 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours:02d}h {mins:02d}m"
    return f"{mins:02d}m {rem:02d}s"


def render_progress_bar(percent: float, width: int = 20) -> str:
    clamped = max(0.0, min(100.0, percent))
    filled = int(round((clamped / 100.0) * width))
    return "█" * filled + "░" * (width - filled)
