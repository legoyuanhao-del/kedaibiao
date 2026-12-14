"""Paragraph-outline qualification for the video catalogue writer."""
from app.services.paragraph_summary import has_complete_project_outline, has_usable_outline


def has_outline(content_json, provider, kind):
    row = {"content_json": content_json}
    if kind == "quick" and provider == "bilibili-official":
        return int(has_usable_outline(row))
    return int(has_complete_project_outline(row))
