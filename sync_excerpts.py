#!/usr/bin/env python3
"""
Reads the 'News Excerpts' note from macOS Apple Notes via osascript,
parses and deduplicates entries by date and source, and updates the
embedded JSON payload inside index.html.
"""

import hashlib
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

NOTE_TITLE = "News Excerpts"
BASE_DIR = Path(__file__).resolve().parent
HTML_FILE = BASE_DIR / "index.html"
STATE_FILE = BASE_DIR / "state.json"

START_MARKER = "// EXCERPTS_DATA_START"
END_MARKER = "// EXCERPTS_DATA_END"

SOURCE_ALIASES = {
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
    "time": "Time",
    "visual capitalist": "Visual Capitalist",
    "wikipedia": "Wikipedia",
    "gemini": "Gemini",
}

SOURCE_LINE_RE = re.compile(r"^(?:source|publication)\s*:\s*(.+)$", re.IGNORECASE)
DATE_LINE_RE = re.compile(
    r"^(?:date)\s*:\s*(?P<date>\d{4}[-/\.]\d{1,2}[-/\.]\d{1,2}|\d{1,2}[-/\.]\d{1,2}[-/\.]\d{2,4}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{2,4})(?:,\s*\d{1,2}:\d{2}(?:\s*[APap][Mm])?)?$",
    re.IGNORECASE,
)

HEADER_RE = re.compile(
    r"^(?:\[)?(?P<date>"
    r"\d{4}[-/\.]\d{1,2}[-/\.]\d{1,2}"
    r"|\d{1,2}[-/\.]\d{1,2}[-/\.]\d{2,4}"
    r"|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}"
    r")(?:\])?"
    r"(?:\s*[|–—\-]\s*(?P<source>.+))?$"
)


def normalize_source(raw: str) -> str:
    cleaned = raw.strip().strip("[]()-–—|:")
    if not cleaned:
        return "General"
    return SOURCE_ALIASES.get(cleaned.lower(), cleaned)


def normalize_date(raw: str) -> str:
    cleaned = raw.strip().replace(".", "-").replace("/", "-")
    m_short = re.match(r"^(\d{1,2})-(\d{1,2})-(\d{2})$", cleaned)
    if m_short:
        mm, dd, yy = m_short.groups()
        cleaned = f"{int(mm):02d}-{int(dd):02d}-20{yy}"
    for fmt in (
        "%Y-%m-%d",
        "%m-%d-%Y",
        "%b %d, %Y",
        "%B %d, %Y",
        "%b %d %Y",
        "%B %d %Y",
    ):
        try:
            return datetime.strptime(cleaned, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return cleaned


def parse_header_line(line: str) -> Optional[Tuple[Optional[str], Optional[str]]]:
    cleaned = line.strip().lstrip("#*-• ").strip()
    if not cleaned or cleaned.lower().startswith("source:"):
        return None

    m_date = DATE_LINE_RE.match(cleaned)
    if m_date:
        return normalize_date(m_date.group("date")), None

    m = HEADER_RE.match(cleaned)
    if not m:
        return None

    date_str = normalize_date(m.group("date"))
    raw_src = m.groupdict().get("source") or ""
    source_str = normalize_source(raw_src) if raw_src.strip() else None
    return date_str, source_str


def fetch_apple_note(title: str) -> str:
    script = f'''
    tell application "Notes"
        set matchingNotes to every note whose name is "{title}"
        if (count of matchingNotes) is 0 then
            error "Note not found: {title}"
        end if
        return plaintext of item 1 of matchingNotes
    end tell
    '''
    result = subprocess.run(
        ["osascript", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def parse_excerpts(raw_text: str) -> List[Dict[str, str]]:
    lines = [ln.rstrip() for ln in raw_text.splitlines()]
    entries: List[Dict[str, str]] = []
    current_date = datetime.now().strftime("%Y-%m-%d")
    current_source = "General"
    body_lines: List[str] = []

    def flush() -> None:
        nonlocal body_lines, current_source
        cleaned_body: List[str] = []
        block_source: Optional[str] = None

        for bl in body_lines:
            m_src = SOURCE_LINE_RE.match(bl.strip())
            if m_src:
                block_source = normalize_source(m_src.group(1))
                continue
            cleaned_body.append(bl)

        while cleaned_body and cleaned_body[-1] == "":
            cleaned_body.pop()

        text = "\n".join(cleaned_body).strip()
        body_lines = []
        if not text:
            return

        effective_source = block_source or current_source or "General"
        if block_source:
            current_source = block_source

        digest = hashlib.sha256(
            f"{current_date}|{effective_source}|{text[:120]}".encode("utf-8")
        ).hexdigest()[:16]
        entries.append(
            {
                "id": digest,
                "date": current_date,
                "source": effective_source,
                "text": text,
            }
        )

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            if body_lines and body_lines[-1] != "":
                body_lines.append("")
            continue

        if not entries and not body_lines and line.lower() == NOTE_TITLE.lower():
            continue

        if re.match(r"^[-=*]{3,}$", line):
            flush()
            continue

        header = parse_header_line(line)
        if header:
            flush()
            parsed_date, parsed_source = header
            if parsed_date:
                current_date = parsed_date
            if parsed_source:
                current_source = parsed_source
            continue

        body_lines.append(line)

    flush()
    return entries


def load_state() -> Dict[str, Dict[str, str]]:
    if STATE_FILE.exists():
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return {item["id"]: item for item in data}
    return {}


def save_state(items_by_id: Dict[str, Dict[str, str]]) -> List[Dict[str, str]]:
    ordered = sorted(
        items_by_id.values(),
        key=lambda x: (x["date"], x["source"], x["id"]),
        reverse=True,
    )
    STATE_FILE.write_text(
        json.dumps(ordered, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return ordered


def inject_into_html(excerpts: List[Dict[str, str]]) -> None:
    if not HTML_FILE.exists():
        raise FileNotFoundError(f"Missing template: {HTML_FILE}")

    html = HTML_FILE.read_text(encoding="utf-8")
    if START_MARKER not in html or END_MARKER not in html:
        raise ValueError("HTML file is missing EXCERPTS_DATA markers.")

    payload = (
        f"{START_MARKER}\n"
        f"const EXCERPTS = {json.dumps(excerpts, indent=2, ensure_ascii=False)};\n"
        f"{END_MARKER}"
    )

    pattern = re.compile(
        re.escape(START_MARKER) + r".*?" + re.escape(END_MARKER),
        re.DOTALL,
    )
    updated_html, count = pattern.subn(lambda _: payload, html, count=1)
    if count != 1:
        raise RuntimeError("Failed to replace EXCERPTS block in index.html")

    HTML_FILE.write_text(updated_html, encoding="utf-8")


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
    inject_into_html(all_excerpts)
    print(f"Synced '{NOTE_TITLE}': +{added} new (Total: {len(all_excerpts)})")


if __name__ == "__main__":
    main()
