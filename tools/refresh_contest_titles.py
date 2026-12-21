"""Refresh contest display titles from edition sources without changing IDs."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import json
import logging
import re
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

from pypdf import PdfReader

from import_contests import public_request, write_json
from discovery import ARCHIVES_FILE, CATALOG_FILE, CATALOG_SOURCE, TITLE_EVIDENCE_FILE, TUTORIAL_DIRECTORIES, read_json
from icpcarchive_source import BASE, edition_name, page_document
from audit_contest_titles import documents


@lru_cache(maxsize=1024)
def published_name(url):
    if urlsplit(url).netloc != urlsplit(BASE).netloc:
        return None
    return edition_name(page_document(url)[1])


def apply_title(row, title):
    if not title:
        return False
    changed = row.get("title") != title or row.get("official_title") != title
    row.update(title=title, official_title=title)
    return changed



def title_signature(title):
    normalized = unicodedata.normalize("NFKC", title).casefold().strip()
    normalized = re.sub(r"^the\s+", "", normalized)
    return tuple(re.findall(r"[^\W_]+", normalized))


def statement_heading(path, expected):
    signature = title_signature(expected)
    with path.open("rb") as stream:
        reader = PdfReader(stream)
        for page_number, page in enumerate(reader.pages[:2], start=1):
            lines = [line.strip() for line in (page.extract_text() or "").splitlines() if line.strip()][:12]
            for offset, line in enumerate(lines):
                headings = [line]
                if offset + 1 < len(lines):
                    headings.append(f"{line} {lines[offset + 1]}")
                for heading in headings:
                    if title_signature(heading) == signature:
                        if heading != expected and heading.lower().startswith("the "):
                            return heading, page_number
    return None


def verify_statements(data):
    logging.getLogger("pypdf").setLevel(logging.CRITICAL)
    evidence = read_json(data, TITLE_EVIDENCE_FILE, {})
    checked = unreadable = updated = 0
    seen = set()
    for contest_id, path, title, _ in documents(data):
        relative = path.relative_to(data)
        if not title or (contest_id, path) in seen or any(
            relative.is_relative_to(folder) for folder in TUTORIAL_DIRECTORIES
        ):
            continue
        seen.add((contest_id, path))
        checked += 1
        try:
            match = statement_heading(path, title)
        except Exception:
            unreadable += 1
            continue
        if match:
            heading, page = match
            evidence[contest_id] = {"title": heading, "file": str(relative), "page": page}
            updated += 1
            print(f"{contest_id}: {heading}", flush=True)
    if evidence:
        write_json(data / TITLE_EVIDENCE_FILE, evidence)
    print(f"Checked {checked} statement PDFs. Found {updated} matching published title refinements. "
          f"{unreadable} files could not be read.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--verify-statements", action="store_true",
                        help="Check saved PDF headings for exact contest names with their published wording.")
    args = parser.parse_args()
    data = args.data_dir.resolve()
    if args.verify_statements:
        verify_statements(data)
        return

    with public_request(CATALOG_SOURCE + "catalogue.json") as response:
        upstream = json.load(response)
    names = {row["id"]: " ".join(row["name"].split())
             for group in upstream["series"].values() for row in group["contests"] if row.get("name")}
    path = data / CATALOG_FILE
    if path.is_file():
        catalog = json.loads(path.read_text(encoding="utf-8"))
        changed = sum(apply_title(row, names.get(row["id"])) for row in catalog["contests"])
        write_json(path, catalog)
        print(f"Updated {changed} primary catalog titles.", flush=True)

    supplemental = read_json(data, ARCHIVES_FILE, {})
    with ThreadPoolExecutor(max_workers=8) as pool:
        titles = pool.map(published_name, (row.get("source", "") for row in supplemental.values()))
        changed = sum(apply_title(row, title) for row, title in zip(supplemental.values(), titles))
    if supplemental:
        write_json(data / ARCHIVES_FILE, supplemental)
    print(f"Updated {changed} ICPC Archives titles. Contest IDs were preserved.", flush=True)


if __name__ == "__main__":
    main()
