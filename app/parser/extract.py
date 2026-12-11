from collections.abc import Iterator
import hashlib
import re
from app.models import Asset, AssetState, AssetType

LINE_PATTERN = re.compile(
    r"^\s*\[(?P<course>[^\]]+)\]\s*(?:\[(?P<subject>[^\]]+)\]\s*)?(?P<rest>.+?)\s*:\s*(?P<url>\S+)\s*$",
    re.UNICODE,
)

DATE_SUFFIX_PATTERN = re.compile(
    r"^(?P<title>.+?)\s+(?P<date>\d{2}-\d{2}-\d{4}(?:\s+V\d+|\s+\(MPD\))?)\s*$",
    re.UNICODE,
)


def make_asset_id(seq_no: int, url: str) -> str:
    raw = f"{seq_no}:{url}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:16]


def _split_title_and_date(rest: str) -> tuple[str, str]:
    cleaned = " ".join(rest.strip().split())
    match = DATE_SUFFIX_PATTERN.match(cleaned)
    if match:
        return match.group("title").strip(), match.group("date").strip()
    return cleaned, ""


def parse_line(line: str, seq_no: int) -> Asset | None:
    if not line or not line.strip():
        return None
    match = LINE_PATTERN.match(line)
    if not match:
        return None
    course = " ".join(match.group("course").strip().split())
    subject = " ".join((match.group("subject") or "").strip().split())
    title, date = _split_title_and_date(match.group("rest"))
    url = match.group("url").strip()
    if not course or not title or not url:
        return None
    return Asset(
        id=make_asset_id(seq_no, url),
        seq_no=seq_no,
        course=course,
        subject=subject,
        title=title,
        date=date,
        url=url,
        type=AssetType.UNKNOWN.value,
        key="",
        state=AssetState.PENDING.value,
    )


def extract_assets_from_text(content: str, start_seq: int = 1) -> Iterator[Asset]:
    seq = start_seq
    for raw_line in content.splitlines():
        if not raw_line.strip():
            continue
        asset = parse_line(raw_line, seq_no=seq)
        if asset is not None:
            yield asset
            seq += 1
