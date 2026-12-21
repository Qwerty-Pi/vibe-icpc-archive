"""Save problemset PDFs for editions listed only on ICPC Archives."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import fcntl
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from backup_contests import fetch_pdf
from discovery import ARCHIVES_FILE, CATALOG_FILE, PRIVATE_PROGRESS_FILE, read_json
from icpcarchive_source import discover
from import_contests import utc_now, write_json


def known_contests(data):
    contests = list(read_json(data, CATALOG_FILE, {})["contests"])
    database = data / ".archive.sqlite3"
    if database.is_file():
        with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as db:
            db.row_factory = sqlite3.Row
            contests.extend(dict(row) for row in db.execute(
                "SELECT id, title, year FROM contests WHERE sample = 0"
            ))
    return list({row["id"]: row for row in reversed(contests)}.values())


def download(directory, contest_id, urls):
    with TemporaryDirectory(dir=directory) as staging:
        staged = Path(staging)
        targets = {"statement": staged / "statement.pdf", "tutorial": staged / "tutorial.pdf"}
        for url in urls:
            kind = fetch_pdf(staged, targets, url)
            if kind == "saved":
                targets["statement"].replace(directory / f"{contest_id}.pdf")
                return url
            targets["tutorial"].unlink(missing_ok=True)
    return None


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
    discover(known_contests(data), missing=candidates)
    progress["total"] = len(candidates)
    report(f"Found {len(candidates)} unmatched editions with candidate PDF links.")
    records = read_json(data, ARCHIVES_FILE, {})
    with ThreadPoolExecutor(max_workers=workers) as pool:
        jobs = {key: pool.submit(download, directory, key, row["urls"]) for key, row in candidates.items()}
        for key, job in jobs.items():
            url = job.result()
            progress["processed"] += 1
            if not url:
                progress["unavailable"] += 1
                continue
            record = {field: value for field, value in candidates[key].items() if field != "urls"}
            records[key] = dict(record, id=key, pdf_url=url, existence="Documented", pdf_status="External PDF")
            write_json(data / ARCHIVES_FILE, records)
            progress["saved"] += 1
            report(f"Saved {key} from {url}")
    progress["state"] = "Complete"
    report(f"ICPC Archives comparison complete. {progress['saved']} editions added and "
           f"{progress['unavailable']} candidate downloads did not yield a statement.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--workers", type=int, choices=range(1, 17), default=8)
    args = parser.parse_args()
    data = args.data_dir.resolve()
    directory = data / ".private-pdfs"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (data / ".icpcarchives-lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("An ICPC Archives comparison is already running.")
        run(data, directory, args.workers)


if __name__ == "__main__":
    main()
