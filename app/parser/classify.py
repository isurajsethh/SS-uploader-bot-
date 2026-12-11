from urllib.parse import parse_qs, urlparse
from app.models import Asset, AssetType


def classify_url(url: str) -> str:
    cleaned_url = (url or "").strip()
    if not cleaned_url:
        return AssetType.UNKNOWN.value
    parsed = urlparse(cleaned_url)
    host = (parsed.netloc or "").lower()
    path = (parsed.path or "").lower()
    query = parse_qs(parsed.query)

    if "youtu.be" in host or "youtube.com" in host or "youtube-nocookie.com" in host:
        return AssetType.YOUTUBE.value
    if path.endswith(".m3u8") or "m3u8" in query:
        return AssetType.HLS.value
    if path.endswith(".pdf") or "pdf" in query:
        return AssetType.PDF.value
    if path.endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")):
        return AssetType.IMAGE.value
    return AssetType.UNKNOWN.value


def classify_asset(asset: Asset) -> Asset:
    asset.type = classify_url(asset.url)
    return asset
