from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class AssetType(str, Enum):
    YOUTUBE = "YOUTUBE"
    HLS = "HLS"
    PDF = "PDF"
    IMAGE = "IMAGE"
    UNKNOWN = "UNKNOWN"


class AssetState(str, Enum):
    PENDING = "pending"
    DOWNLOADING = "downloading"
    DOWNLOADED = "downloaded"
    UPLOADING = "uploading"
    DONE = "done"
    FAILED = "failed"
    TOKEN_EXPIRED = "token_expired"
    SKIPPED = "skipped"


@dataclass
class Asset:
    """Represents a single parsed and queued media/document item."""

    id: str
    seq_no: int
    course: str
    subject: str
    title: str
    date: str
    url: str
    type: str = AssetType.UNKNOWN.value
    key: str = ""
    state: str = AssetState.PENDING.value
    attempts: int = 0
    file_path: str | None = None
    tg_msg_id: int | None = None
    error: str | None = None
    extra: dict[str, Any] = field(default_factory=dict, repr=False)

    def format_caption(self, footer: str = "Extracted By: Mr.Sanskari", max_len: int = 1024) -> str:
        """Build Telegram caption matching the user's screenshot layout."""
        idx_str = f"{self.seq_no:03d}"
        ext_hint = ".mp4" if self.type in (AssetType.YOUTUBE.value, AssetType.HLS.value) else (
            ".pdf" if self.type == AssetType.PDF.value else (
                ".png" if self.type == AssetType.IMAGE.value else ""
            )
        )
        title_clean = self.title.strip()
        if ext_hint and not title_clean.lower().endswith(ext_hint):
            title_display = f"{title_clean} {ext_hint}"
        else:
            title_display = title_clean

        batch_line = self.course.strip()
        if self.subject.strip():
            batch_line = f"{batch_line} ({self.subject.strip()})"

        footer_clean = footer.strip() or "Extracted By: Mr.Sanskari"

        body = (
            f"🆔 Index: {idx_str}.\n\n"
            f"📒 Title: {title_display}\n\n"
            f"📚 Batch Name: {batch_line}\n\n"
            f"📥 {footer_clean}"
        )
        if len(body) <= max_len:
            return body

        overflow = len(body) - max_len + 3
        trimmed_title = title_display[:-overflow].rstrip() + "..." if len(title_display) > overflow else title_display[:40]
        return (
            f"🆔 Index: {idx_str}.\n\n"
            f"📒 Title: {trimmed_title}\n\n"
            f"📚 Batch Name: {batch_line}\n\n"
            f"📥 {footer_clean}"
        )[:max_len]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("extra", None)
        return data

    @classmethod
    def from_row(cls, row: Any) -> "Asset":
        return cls(
            id=row["id"],
            seq_no=int(row["seq_no"] or 0),
            course=row["course"],
            subject=row["subject"] or "",
            title=row["title"],
            date=row["date"] or "",
            url=row["url"],
            type=row["type"] or AssetType.UNKNOWN.value,
            key=row["key"] or "",
            state=row["state"] or AssetState.PENDING.value,
            attempts=int(row["attempts"] or 0),
            file_path=row["file_path"],
            tg_msg_id=row["tg_msg_id"],
            error=row["error"],
        )
