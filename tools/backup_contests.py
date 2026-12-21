"""Save problemset PDFs for authenticated administrator downloads only."""

import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import fcntl
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time

from pypdf import PdfReader

from import_contests import (
    CATALOG_FILE, CATALOG_SOURCE, VALID_ID, normalise, public_request, utc_now, write_json,
)
from discovery import OPEN_ALIASES, PRIVATE_DIRECTORY, PRIVATE_PROGRESS_FILE, read_json
from icpcarchive_source import discover as discover_icpcarchive

MAX_BYTES = 80 * 1024 * 1024
DISK_RESERVE = 3 * 1024**3


def local_pdfs(data):
    database = data / ".archive.sqlite3"
    if not database.is_file():
        return {}
    with sqlite3.connect(database) as db:
        files = db.execute("SELECT id, path FROM contests WHERE sample = 0").fetchall()
    paths = {}
    for contest_id, relative in files:
        path = data / relative
        if path.resolve() == path and path.is_file():
            paths[contest_id] = path
    return paths


def fetch_pdf(directory, destination, url):
    if shutil.disk_usage(directory).free < DISK_RESERVE + MAX_BYTES:
        return False
    path = None
    try:
        with public_request(url) as response:
            length = response.headers.get("Content-Length")
            if length and int(length) > MAX_BYTES:
                return False
            started = time.monotonic()
            with tempfile.NamedTemporaryFile(dir=directory, prefix=".download-", delete=False) as target:
                path = Path(target.name)
                size = 0
                while chunk := response.read(128 * 1024):
                    size += len(chunk)
                    if size > MAX_BYTES or time.monotonic() - started > 60:
                        return False
                    if size == len(chunk) and not chunk[:1024].lstrip().startswith(b"%PDF-"):
                        return False
                    target.write(chunk)
        with path.open("rb") as stream:
            pdf = PdfReader(stream)
            if pdf.is_encrypted or not len(pdf.pages):
                return False
        os.link(path, destination)
        return True
    except FileExistsError:
        return destination.is_file()
    except Exception:
        return False
    finally:
        if path is not None:
            path.unlink(missing_ok=True)


def save_one(directory, contest_id, local, urls):
    if not VALID_ID.fullmatch(contest_id):
        return "unavailable"
    target = directory / f"{contest_id}.pdf"
    if target.is_file():
        return "existing"
    if local:
        try:
            os.link(local, target)
            return "saved"
        except FileExistsError:
            return "existing"
        except OSError:
            pass
    for url in urls:
        if fetch_pdf(directory, target, url):
            return "saved"
    return "unavailable"


def backup(data, directory, workers, selected):
    catalog = read_json(data, CATALOG_FILE, {"contests": []})
    if not catalog["contests"]:
        raise SystemExit("Run contest discovery before the private backup.")
    progress = {"state": "Running", "total": 0, "processed": 0, "saved": 0,
                "existing": 0, "unavailable": 0, "events": []}

    def report(message):
        progress["updated_at"] = utc_now()
        progress["events"] = [*progress["events"], {"at": progress["updated_at"], "message": message}][-60:]
        write_json(data / PRIVATE_PROGRESS_FILE, progress)

    report("Preparing the private backup and fetching alternate PDF addresses.")
    try:
        with public_request(CATALOG_SOURCE + "catalogue.json") as response:
            _, _, sources = normalise(json.load(response))
    except (OSError, ValueError, KeyError):
        sources = {}
        report("Alternate sources were unavailable; continuing with verified catalogue URLs.")

    try:
        archive_sources = discover_icpcarchive(catalog["contests"], log=report)
        report(f"Compared against ICPC Archives: found PDF links for {len(archive_sources):,} matched editions.")
    except Exception as error:
        archive_sources = {}
        report(f"ICPC Archives comparison could not finish ({type(error).__name__}); continuing with known sources.")

    local = local_pdfs(data)
    jobs = {}
    for row in catalog["contests"]:
        contest_id = row["id"]
        if row["existence"] == "Upcoming" or (selected and contest_id not in selected):
            continue
        hosted = local.pop(contest_id, None) or local.pop(OPEN_ALIASES.get(contest_id), None)
        alternatives, _ = sources.get(contest_id, ([], []))
        candidates = [row["pdf_url"]] if row.get("pdf_url") else []
        urls = tuple(dict.fromkeys([*candidates, *alternatives, *archive_sources.get(contest_id, [])]))[:12]
        if hosted or urls:
            jobs[contest_id] = (hosted, urls)
    for contest_id, hosted in local.items():
        if not selected or contest_id in selected:
            jobs[contest_id] = (hosted, tuple(archive_sources.get(contest_id, []))[:12])
    progress["total"] = len(jobs)
    report(f"Checking {len(jobs):,} editions with at least one known PDF address or local copy.")

    updated = time.monotonic()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = {pool.submit(save_one, directory, contest_id, hosted, urls): contest_id
                   for contest_id, (hosted, urls) in jobs.items()}
        while pending:
            done, _ = wait(pending, timeout=4, return_when=FIRST_COMPLETED)
            last_id = None
            for future in done:
                last_id = pending.pop(future)
                progress[future.result()] += 1
                progress["processed"] += 1
            if time.monotonic() - updated >= 6:
                report(f"{progress['processed']:,}/{len(jobs):,} checked; {progress['saved']:,} new private copies."
                       + (f" Last checked {last_id}." if last_id else ""))
                updated = time.monotonic()

    progress["state"] = "Complete"
    report(f"Finished. {progress['saved']:,} PDFs saved privately and {progress['existing']:,} already backed up. "
           f"{progress['unavailable']:,} could not be copied.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path(os.environ.get("ICPC_DATA_DIR", "data")))
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--contest", action="append", default=[], help="Check only this contest ID; repeatable.")
    args = parser.parse_args()
    if not 1 <= args.workers <= 16:
        parser.error("--workers must be between 1 and 16")
    data = args.data_dir.resolve()
    directory = data / PRIVATE_DIRECTORY
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / ".lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("A private PDF backup is already running.")
        backup(data, directory, args.workers, set(args.contest))


if __name__ == "__main__":
    main()
