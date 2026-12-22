"""Search published contest sources for editions with no statement in the archive."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import fcntl
import os
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

from import_contests import (
    CATALOG_SOURCE, VALID_ID, discover_page_pdfs, source_urls, utc_now, web_url, write_json,
)
from backup_contests import orientation
from backfill_codeforces import read_public_json, save_pdf
from discovery import (
    CATALOG_FILE, OPEN_ALIASES, PRIVATE_PROGRESS_FILE, TUTORIAL_DIRECTORIES, read_json, statement_pdf_ids,
)
from icpcarchive_source import page_document, statement_link

REPORT_FILE = ".statement-research-results.json"
SOURCE_LINKS = ".statement-research-sources.json"


def missing_rows(data):
    statements = statement_pdf_ids(data)
    local, renames = set(), {}
    database = data / ".archive.sqlite3"
    if database.is_file():
        with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as db:
            local = {key for key, path in db.execute("SELECT id,path FROM contests")
                     if (data / path).is_file() and not any(
                         Path(path).is_relative_to(folder) for folder in TUTORIAL_DIRECTORIES
                     )}
            try:
                renames = dict(db.execute("SELECT source_id,current_id FROM contest_renames"))
            except sqlite3.OperationalError:
                pass
    for row in read_json(data, CATALOG_FILE, {})["contests"]:
        key = row["id"]
        display = renames.get(key, key)
        alias = OPEN_ALIASES.get(key, key)
        linked = {key, display, alias, renames.get(alias, alias), *row.get("document_aliases", ())}
        if VALID_ID.fullmatch(display) and not (linked & (statements | local) or row.get("pdf_url")):
            yield row, display


def sources_for(row, upstream, seeds):
    key = row["id"]
    raw = upstream.get(key, {"id": key})
    direct, published_pages, _ = source_urls(raw)
    # A named contest's own source page can also publish a booklet under
    # "website"; require the edition year in URLs discovered from that page.
    organizer_pages = []
    for source in raw.get("sources", ()):
        if source.get("scope") or source.get("url_state") in {"dead", "replaced"}:
            continue
        url = web_url(source.get("url", ""))
        if url and "website" in source.get("roles", ()) and not urlsplit(url).path.endswith(".pdf"):
            organizer_pages.append(url)
    verified = seeds.get(key, [])
    return list(dict.fromkeys([*verified, *direct])), published_pages, list(dict.fromkeys(organizer_pages))[:3]


def inspect_edition(job, directory, upstream, seeds):
    row, display = job
    direct, statement_pages, organizer_pages = sources_for(row, upstream, seeds)
    outcome = {
        "id": display, "title": row["title"], "year": row.get("year"), "area": row.get("area"),
        "search_query": f'{row["title"]} {row.get("year") or ""} problem set filetype:pdf',
        "pages": [*statement_pages, *organizer_pages], "attempts": {},
    }

    def candidates():
        yield from direct
        for page in statement_pages:
            for url in discover_page_pdfs(page):
                if statement_link(url, ""):
                    yield url
        year = row.get("year")
        for page in organizer_pages:
            for url, label in page_document(page)[0]:
                if year and re.search(rf"(?<!\d){year}(?!\d)", unquote(url)) and statement_link(url, label):
                    yield url

    checked = outcome["attempts"]
    for url in candidates():
        if url in checked:
            continue
        with TemporaryDirectory(dir=directory) as working:
            staged = Path(working) / "statement.pdf"
            result = save_pdf(url, staged)
            if result == "saved" and orientation(staged) != "statement":
                result = "not a statement"
            checked[url] = result
            if result == "saved":
                target = directory / f"{display}.pdf"
                try:
                    os.link(staged, target)
                except FileExistsError:
                    outcome["status"] = "already available"
                    return outcome
                outcome.update(status="saved", pdf_url=url)
                return outcome
    outcome["status"] = "no verified PDF" if checked or outcome["pages"] else "no indexed statement source"
    return outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--workers", type=int, choices=range(1, 17), default=12)
    parser.add_argument("--contest", action="append", default=[], help="Check only these contest IDs.")
    args = parser.parse_args()
    data = args.data_dir.resolve()
    destination = data / ".private-pdfs"
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)

    with (data / ".statement-research.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        jobs = [(row, display) for row, display in missing_rows(data)
                if not args.contest or {row["id"], display}.intersection(args.contest)]
        seeds = read_json(Path(__file__).resolve().parents[1] / "data", "statement-research.json", {})
        snapshot = read_public_json(CATALOG_SOURCE + "catalogue.json")
        upstream = {row["id"]: row for series in snapshot["series"].values() for row in series["contests"]}
        totals = Counter()
        results = read_json(data, REPORT_FILE, {})
        evidence = read_json(data, SOURCE_LINKS, {})
        progress = {"state": "Running", "total": len(jobs), "processed": 0, "saved": 0, "events": []}

        def report(message):
            stamp = utc_now()
            print(message, flush=True)
            progress["updated_at"] = stamp
            progress["events"] = [*progress["events"], {"at": stamp, "message": message}][-60:]
            write_json(data / PRIVATE_PROGRESS_FILE, progress)

        report(f"Searching published sources for {len(jobs)} contests without a statement.")
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            tasks = {pool.submit(inspect_edition, job, destination, upstream, seeds): job[0]["id"] for job in jobs}
            for task in as_completed(tasks):
                contest_id = tasks[task]
                result = task.result()
                results[contest_id] = result
                totals[result["status"]] += 1
                progress["processed"] += 1
                if result["status"] == "saved":
                    evidence[contest_id] = result["pdf_url"]
                    write_json(data / SOURCE_LINKS, evidence)
                    write_json(data / REPORT_FILE, results)
                    progress["saved"] += 1
                    report(f"Saved statement for {result['id']}.")
                elif progress["processed"] % 50 == 0:
                    write_json(data / REPORT_FILE, results)
                    report(f"Checked {progress['processed']} of {len(jobs)} contests.")
        write_json(data / REPORT_FILE, results)
        progress["state"] = "Complete"
        report(f"Published-source search complete: {dict(totals)}.")


if __name__ == "__main__":
    main()
