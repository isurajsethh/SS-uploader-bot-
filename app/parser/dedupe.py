import hashlib
import re
from urllib.parse import parse_qs, urlparse
from app.models import Asset, AssetType

NUMERIC_CHAIN_RE = re.compile(r"/(\d+(?:\.\d+){2,})(?:\.[a-zA-Z0-9]+)?$")
YT_ID_RE = re.compile(r"(?:youtu\.be/|v=|/embed/|/shorts/)([A-Za-z0-9_-]{11})")


def build_dedupe_key(asset: Asset) -> str:
    """Compute canonical deduplication key per project rules."""
    parsed = urlparse(asset.url.strip())
    path = parsed.path or ""
    query = parse_qs(parsed.query)

    if asset.type == AssetType.YOUTUBE.value:
        m = YT_ID_RE.search(asset.url)
        yt_id = m.group(1) if m else path.strip("/")
        return f"yt:{yt_id}"

    chain_match = NUMERIC_CHAIN_RE.search(path)
    if chain_match:
        chain = chain_match.group(1)
        if asset.type == AssetType.HLS.value:
            return f"hls:{chain}"
        if asset.type == AssetType.PDF.value:
            pdf_idx = query.get("pdf", ["1"])[0]
            return f"pdf:{chain}:p{pdf_idx}"
        ext = path.rsplit(".", 1)[-1].lower() if "." in path else asset.type.lower()
        return f"{ext}:{chain}"

    digest = hashlib.sha1(f"{parsed.netloc}{path}".encode("utf-8")).hexdigest()[:20]
    if asset.type == AssetType.PDF.value:
        pdf_idx = query.get("pdf", ["1"])[0]
        return f"pdf:{digest}:p{pdf_idx}"
    return f"{asset.type.lower()}:{digest}"


def assign_dedupe_key(asset: Asset) -> Asset:
    raw_key = build_dedupe_key(asset)
    asset.key = hashlib.sha1(raw_key.encode("utf-8")).hexdigest()
    return asset
