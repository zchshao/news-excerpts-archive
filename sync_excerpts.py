#!/usr/bin/env python3
"""Sync excerpts from Apple Notes ('News Excerpts') into state.json."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path

NOTE_TITLE = "News Excerpts"
BASE_DIR = Path(__file__).resolve().parent
STATE_PATH = BASE_DIR / "state.json"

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


def fetch_apple_note(note_title: str) -> str:
    """Read plaintext body of the target note from Apple Notes via AppleScript."""
    escaped_title = note_title.replace('"', '\\"')
    applescript = f'''
    tell application "Notes"
        set matchingNotes to every note whose name is "{escaped_title}"
        if (count of matchingNotes) is 0 then
            error "Note not found: {escaped_title}"
        end if
        return plaintext of item 1 of matchingNotes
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
    """Standardize publication capitalization and common abbreviations."""
    cleaned = re.sub(r"\s+", " ", raw).strip()
    if not cleaned:
        return "General"
    return SOURCE_MAP.get(cleaned.lower(), cleaned)


def normalize_date(raw: str) -> str:
    """Convert dates like '6/21/26, 15:45' or '12/8/26' into YYYY-MM-DD."""
    date_part = raw.split(",")[0].strip()
    for fmt in ("%m/%d/%y", "%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(date_part, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return date_part


def make_id(date_str: str, source: str, text: str) -> str:
    """Generate a stable 16-char hash ID for deduplication."""
    key = f"{date_str}|{source}|{text[:120]}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def parse_excerpts(raw_note: str) -> list[dict]:
    """Parse note blocks ending with Source: and Date: lines into structured dicts."""
    cleaned = re.sub(r"^\s*News Excerpts\s*\n+", "", raw_note)
    cleaned = cleaned.replace("\ufffc", "").replace("\xa0", " ")

    pattern = re.compile(
        r"(?P<text>.*?)\n\s*Source:\s*(?P<source>[^\n]+)\n\s*Date:\s*(?P<date>[^\n]+)",
        re.DOTALL | re.IGNORECASE,
    )

    excerpts: list[dict] = []
    seen_ids: set[str] = set()

    for match in pattern.finditer(cleaned):
        text = match.group("text").strip()
        if not text:
            continue

        source = normalize_source(match.group("source"))
        date_str = normalize_date(match.group("date"))
        digest = make_id(date_str, source, text)

        if digest not in seen_ids:
            seen_ids.add(digest)
            excerpts.append(
                {
                    "id": digest,
                    "date": date_str,
                    "source": source,
                    "text": text,
                }
            )

    return excerpts


def load_state() -> dict[str, dict]:
    """Load existing excerpts keyed by ID from state.json."""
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
    """Sort excerpts newest-first and write them cleanly to state.json."""
    sorted_excerpts = sorted(
        existing.values(),
        key=lambda x: (x.get("date", ""), x.get("id", "")),
        reverse=True,
    )
    STATE_PATH.write_text(
        json.dumps(sorted_excerpts, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return sorted_excerpts


def main() -> None:
    raw_note = fetch_apple_note(NOTE_TITLE)
    parsed = parse_excerpts(raw_note)

    existing = load_state()
    added = 0
    for item in parsed:
        if item["id"] not in existing:
            existing[item["id"]] = item
            added += 1

    all_excerpts = save_state(existing)
    print(f"Synced '{NOTE_TITLE}': +{added} new (Total: {len(all_excerpts)})")


if __name__ == "__main__":
    main()
