#!/usr/bin/env python3
"""Sync clipped charts from Apple Notes into charts.json and images/."""

from __future__ import annotations

import base64
import hashlib
import html
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path

NOTE_TITLE = "News Charts"  # Change to match your exact Apple Note title
BASE_DIR = Path(__file__).resolve().parent
STATE_PATH = BASE_DIR / "charts.json"
IMAGES_DIR = BASE_DIR / "images"

SOURCE_MAP = {
    "economist": "The Economist",
    "the economist": "The Economist",
    "wsj": "WSJ",
    "wall street journal": "WSJ",
    "the wall street journal": "WSJ",
    "new yorker": "The New Yorker",
    "the new yorker": "The New Yorker",
    "noahpinion": "Noahpinion",
    "substack": "Substack",
    "newsweek": "Newsweek",
    "visual capitalist": "Visual Capitalist",
    "wiki": "Wiki",
    "wikipedia": "Wiki",
    "gemini": "Gemini",
    "time": "Time",
}


def fetch_apple_note_html(note_title: str) -> str:
    """Read HTML body of the target note from Apple Notes via AppleScript."""
    escaped_title = note_title.replace('"', '\\"')
    applescript = f'''
    tell application "Notes"
        set matchingNotes to every note whose name is "{escaped_title}"
        if (count of matchingNotes) is 0 then
            error "Note not found: {escaped_title}"
        end if
        return body of item 1 of matchingNotes
    end tell
    '''
    result = subprocess.run(
        ["osascript", "-e", applescript],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def normalize_source(raw: str) -> str:
    cleaned = re.sub(r"\s+", " ", raw).strip()
    if not cleaned:
        return "General"
    return SOURCE_MAP.get(cleaned.lower(), cleaned)


def normalize_date(raw: str) -> str:
    date_part = raw.split(",")[0].strip()
    for fmt in ("%m/%d/%y", "%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(date_part, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return date_part


def html_to_plain_lines(fragment: str) -> list[str]:
    """Convert HTML block tags to newlines and strip remaining tags."""
    text = re.sub(r"<(br|div|p|li|tr)[^>]*>", "\n", fragment, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text).replace("\xa0", " ").replace("\ufffc", "")
    return [line.strip() for line in text.splitlines() if line.strip()]

def save_embedded_image(src_attr: str, date_str: str, source: str) -> tuple[str, str] | None:
    """Decode base64 data URI (or copy local file URI) into images/ and return (id, rel_path)."""
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)

    if src_attr.startswith("data:image/"):
        match = re.match(r"^data:image/([a-zA-Z0-9+.-]+);base64,(.+)$", src_attr, re.DOTALL)
        if not match:
            return None
        ext = match.group(1).lower().replace("jpeg", "jpg").replace("svg+xml", "svg")
        raw_bytes = base64.b64decode(match.group(2))
    elif src_attr.startswith("file://"):
        local_path = Path(html.unescape(src_attr[7:]))
        if not local_path.exists():
            return None
        ext = local_path.suffix.lstrip(".").lower() or "png"
        raw_bytes = local_path.read_bytes()
    else:
        return None

    img_hash = hashlib.sha256(raw_bytes).hexdigest()[:16]
    slug = re.sub(r"[^a-z0-9]+", "-", source.lower()).strip("-") or "chart"
    filename = f"{date_str}_{slug}_{img_hash}.{ext}"
    out_path = IMAGES_DIR / filename

    if not out_path.exists():
        out_path.write_bytes(raw_bytes)

    if ext in ("heic", "heif"):
        jpg_path = out_path.with_suffix(".jpg")
        try:
            subprocess.run(
                ["sips", "-s", "format", "jpeg", str(out_path), "--out", str(jpg_path)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if jpg_path.exists():
                out_path.unlink(missing_ok=True)
                out_path = jpg_path
                filename = jpg_path.name
        except (subprocess.CalledProcessError, FileNotFoundError):
            pass

    return img_hash, f"images/{filename}"

def parse_charts(raw_html: str) -> list[dict]:
    """Split Apple Note HTML on <hr> dividers and extract Source, Date, caption, and image."""
    sections = re.split(r"<hr\b[^>]*>", raw_html, flags=re.IGNORECASE)
    charts: list[dict] = []
    seen_ids: set[str] = set()

    for section in sections:
        img_match = re.search(r'<img\b[^>]*\bsrc=["\']([^"\']+)["\']', section, re.IGNORECASE)
        if not img_match:
            continue

        lines = html_to_plain_lines(section)
        source_raw = ""
        date_raw = ""
        caption_lines: list[str] = []

        for line in lines:
            if line.lower().startswith("source:"):
                source_raw = line.split(":", 1)[1].strip()
            elif line.lower().startswith("date:"):
                date_raw = line.split(":", 1)[1].strip()
            elif line != NOTE_TITLE:
                caption_lines.append(line)

        source = normalize_source(source_raw)
        date_str = normalize_date(date_raw) if date_raw else datetime.now().strftime("%Y-%m-%d")
        saved = save_embedded_image(img_match.group(1), date_str, source)
        if not saved:
            continue

        item_id, rel_image_path = saved
        if item_id not in seen_ids:
            seen_ids.add(item_id)
            charts.append(
                {
                    "id": item_id,
                    "date": date_str,
                    "source": source,
                    "caption": " ".join(caption_lines),
                    "image": rel_image_path,
                }
            )

    return charts


def load_state() -> dict[str, dict]:
    if not STATE_PATH.exists():
        return {}
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return {item["id"]: item for item in data if "id" in item}
    except (json.JSONDecodeError, OSError):
        pass
    return {}


def save_state(existing: dict[str, dict]) -> list[dict]:
    sorted_items = sorted(
        existing.values(),
        key=lambda x: (x.get("date", ""), x.get("id", "")),
        reverse=True,
    )
    STATE_PATH.write_text(
        json.dumps(sorted_items, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return sorted_items


def main() -> None:
    raw_html = fetch_apple_note_html(NOTE_TITLE)
    parsed = parse_charts(raw_html)

    existing = load_state()
    added = 0
    for item in parsed:
        if item["id"] not in existing:
            existing[item["id"]] = item
            added += 1

    all_charts = save_state(existing)
    print(f"Synced '{NOTE_TITLE}': +{added} new (Total: {len(all_charts)})")


if __name__ == "__main__":
    main()
