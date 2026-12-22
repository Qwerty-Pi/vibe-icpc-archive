"""Save problemset PDFs for editions listed only on ICPC Archives."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import fcntl
import os
from io import BytesIO
import shutil
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from pypdf import PdfReader, PdfWriter

from backup_contests import DISK_RESERVE, MAX_BYTES, fetch_pdf
from discovery import ARCHIVES_FILE, CATALOG_FILE, PRIVATE_PROGRESS_FILE, STATEMENT_DIRECTORIES, TUTORIAL_DIRECTORIES, read_json, saved_files, statement_pdf_ids
from icpcarchive_source import discover, edition_id, problem_pdf_links
from import_contests import public_request, utc_now, write_json


def known_contests(data):
    catalog = read_json(data, CATALOG_FILE, {})
    contests = {row["id"]: row for row in catalog["contests"]}
    saved = statement_pdf_ids(data)
    renames = {}
    database = data / ".archive.sqlite3"
    if database.is_file():
        with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as db:
            db.row_factory = sqlite3.Row
            if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'contest_renames'").fetchone():
                renames = dict(db.execute("SELECT source_id, current_id FROM contest_renames"))
            for row in db.execute("SELECT id, title, year, region, path FROM contests WHERE sample = 0"):
                relative = Path(row["path"])
                if (data / relative).is_file() and not any(
                    relative.is_relative_to(folder) for folder in TUTORIAL_DIRECTORIES
                ):
                    contests.setdefault(row["id"], dict(row))["has_statement"] = True
    for contest_id, row in contests.items():
        row["display_id"] = renames.get(contest_id, contest_id)
        linked_ids = {contest_id, row["display_id"], *row.get("document_aliases", ())}
        row["has_statement"] = bool(row.get("has_statement") or row.get("pdf_url") or linked_ids & saved)
    return list(contests.values())


def merge_problems(destination, problems, title):
    if not problems or shutil.disk_usage(destination.parent).free < DISK_RESERVE + MAX_BYTES:
        return []
    sources = []
    remaining = MAX_BYTES
    writer = PdfWriter()
    writer.add_metadata({"/Title": title})
    for problem, links in problems.items():
        for url in dict.fromkeys(problem_pdf_links(links)):
            try:
                with public_request(url) as response:
                    content = response.read(remaining + 1)
                if len(content) > remaining or not content.startswith(b"%PDF-"):
                    continue
                reader = PdfReader(BytesIO(content))
                if reader.is_encrypted or not len(reader.pages):
                    continue
                writer.append(reader, outline_item=f"Problem {problem}", import_outline=False)
            except Exception:
                continue
            remaining -= len(content)
            sources.append(url)
            break
        else:
            return []
    writer.write(destination)
    return sources


def download(directory, contest_id, record):
    with TemporaryDirectory(dir=directory) as staging:
        staged = Path(staging)
        targets = {"statement": staged / "statement.pdf", "tutorial": staged / "tutorial.pdf"}
        sources = merge_problems(targets["statement"], record["problems"], record["title"])
        if not sources:
            for url in record["urls"]:
                kind = fetch_pdf(staged, targets, url)
                if kind == "saved":
                    sources = [url]
                    break
                targets["tutorial"].unlink(missing_ok=True)
        if sources:
            try:
                os.link(targets["statement"], directory / f"{contest_id}.pdf")
            except FileExistsError:
                return []
        return sources


def run(data, directory, workers):
    progress = {"state": "Running", "total": 0, "processed": 0, "saved": 0, "existing": 0,
                "unavailable": 0, "events": []}

    def report(message):
        print(message, flush=True)
        progress["updated_at"] = utc_now()
        progress["events"] = [*progress["events"], {"at": progress["updated_at"], "message": message}][-60:]
        write_json(data / PRIVATE_PROGRESS_FILE, progress)

    report("Comparing ICPC Archives with the current catalog.")
    candidates = {}
    outcomes = {}
    discover(known_contests(data), missing=candidates, outcomes=outcomes)
    progress["total"] = len(candidates)
    report(f"Found {len(candidates)} editions missing statements with candidate PDF links.")
    records = read_json(data, ARCHIVES_FILE, {})
    with ThreadPoolExecutor(max_workers=workers) as pool:
        jobs = {pool.submit(download, directory, row["file_id"], row): key for key, row in candidates.items()}
        for job in as_completed(jobs):
            key = jobs[job]
            candidate = candidates[key]
            sources = job.result()
            outcomes[candidate["source"]] = {
                "id": key, "title": candidate["title"], "status": "saved" if sources else "no complete PDF",
                "problem_count": len(candidate["problems"]),
            }
            progress["processed"] += 1
            if not sources:
                progress["unavailable"] += 1
                continue
            record = {field: value for field, value in candidates[key].items() if field not in {"urls", "problems", "file_id"}}
            records[key] = dict(record, id=key, problem_pdf_sources=sources, existence="Documented",
                                pdf_status="Saved statement")
            write_json(data / ARCHIVES_FILE, records)
            progress["saved"] += 1
            report(f"Saved {key} using {len(sources)} source PDFs.")
    write_json(data / ".icpcarchives-audit.json", outcomes)
    progress["state"] = "Complete"
    report(f"ICPC Archives comparison complete. {progress['saved']} editions added and "
           f"{progress['unavailable']} candidate downloads did not yield a statement.")



def rename_existing(data, directory):
    records = read_json(data, ARCHIVES_FILE, {})
    renamed = 0
    for old_id, record in list(records.items()):
        if not old_id.startswith("icpcarchives-"):
            continue
        new_id = edition_id(record["source"], record["year"], record["title"])
        source = directory / f"{old_id}.pdf"
        if not new_id or not source.is_file():
            continue
        target = directory / f"{new_id}.pdf"
        existing = list(saved_files(data, STATEMENT_DIRECTORIES, target.name))
        if new_id in records or any(not path.samefile(source) for path in existing):
            print(f"Skipped {old_id}: {new_id} is already in use.", flush=True)
            continue
        if not target.exists():
            os.link(source, target)
        records[new_id] = dict(record, id=new_id)
        del records[old_id]
        write_json(data / ARCHIVES_FILE, records)
        source.unlink()
        renamed += 1
        print(f"{old_id} -> {new_id}", flush=True)
    print(f"Renamed {renamed} imported editions.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--workers", type=int, choices=range(1, 17), default=8)
    parser.add_argument("--rename-existing-only", action="store_true",
                        help="Rename previously imported booklets to location-year IDs.")
    args = parser.parse_args()
    data = args.data_dir.resolve()
    directory = data / ".private-pdfs"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (data / ".icpcarchives-lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("An ICPC Archives comparison is already running.")
        if args.rename_existing_only:
            rename_existing(data, directory)
        else:
            run(data, directory, args.workers)


if __name__ == "__main__":
    main()
