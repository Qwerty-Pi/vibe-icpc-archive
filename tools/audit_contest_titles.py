"""Compare catalog titles with headings from the first two pages of saved PDFs."""

import argparse
import json
from pathlib import Path
import re
import sqlite3
import sys
import unicodedata

from pypdf import PdfReader

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from discovery import (  # noqa: E402
    CATALOG_FILE, PRIVATE_DIRECTORY, PRIVATE_TUTORIAL_DIRECTORY, read_json,
)

YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
HEADING = re.compile(
    r"\bicpc\b|\bacm\b|world finals|\bregional\b|\bchampionship\b|"
    r"programming (?:contest|competition)|\bqualifier\b", re.I
)
GENERIC = set(
    "acm icpc international collegiate programming contest competition regional finals "
    "championship qualifier problem problems problemset set statement statements tutorial solutions "
    "the of at in and division".split()
)


def name_words(title):
    title = unicodedata.normalize("NFKD", YEAR.sub("", title.casefold()))
    title = "".join(char for char in title if not unicodedata.combining(char))
    return set(re.findall(r"[^\W\d_]+", title)) - GENERIC


def headings(pdf):
    for index in range(min(2, len(pdf.pages))):
        try:
            raw = pdf.pages[index].extract_text() or ""
        except Exception:
            continue
        lines = [" ".join(line.split()) for line in raw.splitlines() if line.strip()][:12]
        for offset, line in enumerate(lines):
            if len(line) > 180 or not HEADING.search(line):
                continue
            if offset + 1 < len(lines) and YEAR.fullmatch(lines[offset + 1]):
                line += " " + lines[offset + 1]
            if name_words(line):
                yield line, f"page {index + 1}, line {offset + 1}"
    try:
        title = pdf.metadata.title if pdf.metadata else ""
        if title and len(title) <= 180 and HEADING.search(title) and name_words(title):
            yield " ".join(title.split()), "PDF metadata"
    except Exception:
        pass


def audit(path, expected, year):
    try:
        with path.open("rb") as stream:
            candidates = list(dict.fromkeys(headings(PdfReader(stream))))
    except Exception as exc:
        return {"status": "unreadable", "error": type(exc).__name__}
    if not expected:
        status = "missing_catalog_title"
    elif not candidates:
        status = "no_title_found"
    else:
        expected_words = name_words(expected)
        expected_years = set(YEAR.findall(expected))
        if year:
            expected_years.add(str(year))
        comparisons = []
        for title, location in candidates:
            words = name_words(title)
            years = set(YEAR.findall(title))
            shared = expected_words & words
            shorter = min(len(expected_words), len(words))
            name_differs = bool(shorter and len(shared) * 2 < shorter)
            if shorter == 2 and len(shared) == 1 and len(expected_words) == len(words):
                name_differs = True
            year_differs = bool(expected_years and years and expected_years.isdisjoint(years))
            comparisons.append({
                "title": title, "location": location,
                "name_differs": name_differs, "year_differs": year_differs,
            })
        if all(item["name_differs"] or item["year_differs"] for item in comparisons):
            status = "possible_discrepancy"
        elif any(item["name_differs"] or item["year_differs"] for item in comparisons):
            status = "conflicting_headings"
        else:
            status = "no_discrepancy_detected"
        return {"status": status, "headings": comparisons}
    return {"status": status, "headings": [
        {"title": title, "location": location} for title, location in candidates
    ]}


def documents(data):
    catalog = read_json(data, CATALOG_FILE, {"contests": []})
    expected = {row["id"]: (row["title"], row.get("year")) for row in catalog["contests"]}
    database = data / ".archive.sqlite3"
    if database.is_file():
        with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as db:
            for contest_id, title, year, relative in db.execute(
                "SELECT id, title, year, path FROM contests WHERE sample = 0"
            ):
                path = (data / relative).resolve()
                if path.is_relative_to(data) and path.is_file():
                    yield contest_id, path, title, year
                expected.setdefault(contest_id, (title, year))
    for folder in (PRIVATE_DIRECTORY, PRIVATE_TUTORIAL_DIRECTORY):
        for path in sorted((data / folder).glob("*.pdf")):
            if path.is_file() and path.resolve() == path:
                title, year = expected.get(path.stem, (None, None))
                yield path.stem, path, title, year


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--contest", action="append", help="Restrict to a contest ID. Repeatable.")
    parser.add_argument("--all", action="store_true", help="Include PDFs with no detected discrepancy.")
    args = parser.parse_args()
    data = args.data_dir.resolve()
    if not data.is_dir():
        parser.error(f"Data directory does not exist: {data}")
    checked = reported = 0
    for contest_id, path, title, year in documents(data):
        if args.contest and contest_id not in args.contest:
            continue
        checked += 1
        result = audit(path, title, year)
        if args.all or result["status"] != "no_discrepancy_detected":
            print(json.dumps({
                "id": contest_id, "file": str(path.relative_to(data)),
                "catalog_title": title, "catalog_year": year, **result,
            }, ensure_ascii=False))
            reported += 1
    print(f"Checked {checked} PDFs. Reported {reported}.", file=sys.stderr)


if __name__ == "__main__":
    main()
