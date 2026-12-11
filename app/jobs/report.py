from app.db import Database


async def build_report_text(db: Database) -> str:
    """Generate detailed queue report with type counts, failed items, and ETA."""
    counts = await db.get_counts()
    type_counts = await db.get_type_counts()
    failed = await db.get_failed_assets(limit=10)
    target = await db.get_setting("target_channel_id") or "Not Set"
    footer = await db.get_setting("footer") or "Extracted By: Mr.Sanskari"
    paused = await db.get_setting("is_paused", "0") == "1"

    remaining = counts["pending"] + counts["downloading"] + counts["downloaded"] + counts["uploading"]
    est_minutes = round(remaining * 0.35, 1)

    type_lines = "\n".join(f"  • {k}: {v}" for k, v in sorted(type_counts.items())) or "  • None"
    failed_lines = "\n".join(
        f"  • #{a.seq_no:03d} [{a.state}] {a.title[:45]} — {(a.error or '')[:45]}"
        for a in failed
    ) or "  • Koi failed item nahi hai"

    return (
        f"📊 **SS Uploader — Queue Report**\n\n"
        f"• **Status:** {'⏸️ Paused' if paused else '🟢 Running'}\n"
        f"• **Target Channel:** `{target}`\n"
        f"• **Footer:** `{footer}`\n\n"
        f"**Counts:**\n"
        f"  • Total: `{counts['total']}`\n"
        f"  • Done: `{counts['done']}`\n"
        f"  • Pending/Active: `{remaining}`\n"
        f"  • Failed: `{counts['failed']}`\n"
        f"  • Token Expired: `{counts['token_expired']}`\n"
        f"  • Skipped: `{counts['skipped']}`\n"
        f"  • Est. ETA: `~{est_minutes} min`\n\n"
        f"**By Type:**\n{type_lines}\n\n"
        f"**Recent Failed / Expired:**\n{failed_lines}\n\n"
        f"Developed by :- @Sanskari_DM_Bot"
    )
