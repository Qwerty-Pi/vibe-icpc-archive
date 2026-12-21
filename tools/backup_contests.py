"""Save problemset PDFs for authenticated administrator downloads only."""

import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import fcntl
import json
import os
import re
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time

from pypdf import PdfReader

from import_contests import (
    CATALOG_FILE, CATALOG_SOURCE, VALID_ID, normalise, public_request, utc_now, write_json,
)
from discovery import (
<<<<<<< HEAD
    OPEN_ALIASES, PRIVATE_DIRECTORY, PRIVATE_PROGRESS_FILE, PRIVATE_TUTORIAL_DIRECTORY, read_json,
=======
    OPEN_ALIASES, PRIVATE_DIRECTORY, PRIVATE_PROGRESS_FILE, tutorial_pdf_DIRECTORY, read_json,
>>>>>>> 3abc7b5 (init)
)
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
        if path.resolve() == path and path.is_file() and not path.is_relative_to(tutorial_path(data)):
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
        kind = orientation(path)
        if not kind:
            return False
        os.link(path, destination[kind])
        return "tutorial_saved" if kind == "tutorial" else "saved"
    except FileExistsError:
        if destination["tutorial"].is_file():
            return "tutorial_existing"
        return "existing"
    except Exception:
        return False
    finally:
        if path is not None:
            path.unlink(missing_ok=True)


def orientation(path):
    try:
        with path.open("rb") as stream:
            pdf = PdfReader(stream)
            if pdf.is_encrypted or not len(pdf.pages):
                return None
            first = pdf.pages[0]
            width, height = float(first.mediabox.width), float(first.mediabox.height)
            if int(first.get("/Rotate", 0) or 0) % 180:
                width, height = height, width
            if width > height:
                return "tutorial"
            for page in pdf.pages[:2]:
                try:
                    lines = (page.extract_text() or "").splitlines()
                except Exception:
                    continue
                heading = " ".join(" ".join(lines[:12]).split())
                if re.search(
                    r"\b(?:contest|problem)[ :–—-]+analysis\b|"
                    r"\bthis is an analysis of some possible ways to solve the problems\b",
                    heading, re.I,
                ):
                    return "tutorial"
            return "statement"
    except Exception:
        return None


def reclassify_tutorials(directory, tutorial_directory):
    moved = 0
    for source in directory.glob("*.pdf"):
        if orientation(source) != "tutorial":
            continue
        target = tutorial_directory / source.name
        try:
            if target.exists():
                alternate = tutorial_directory / ".alternates"
                alternate.mkdir(mode=0o700, exist_ok=True)
                os.link(source, alternate / source.name)
                source.unlink()
            else:
                os.replace(source, target)
            (tutorial_directory / source.with_suffix(".reclassified").name).touch()
            moved += 1
        except OSError:
            continue
    return moved


def save_one(directory, tutorial_directory, contest_id, local, urls):
    if not VALID_ID.fullmatch(contest_id):
        return "unavailable"
    targets = {"statement": directory / f"{contest_id}.pdf",
               "tutorial": tutorial_directory / f"{contest_id}.pdf"}
    for kind, target in targets.items():
        if target.is_file():
            return "tutorial_existing" if kind == "tutorial" else "existing"
    if local:
        try:
            kind = orientation(local)
            if kind:
                os.link(local, targets[kind])
                return "tutorial_saved" if kind == "tutorial" else "saved"
        except FileExistsError:
            return "tutorial_existing" if targets["tutorial"].is_file() else "existing"
        except OSError:
            pass
    for url in urls:
        if result := fetch_pdf(directory, targets, url):
            return result
    return "unavailable"


def backup(data, directory, tutorial_directory, workers, selected, classify_only=False):
    catalog = read_json(data, CATALOG_FILE, {"contests": []})
    if not catalog["contests"]:
        raise SystemExit("Run contest discovery before the PDF backup.")
    progress = {"state": "Running", "total": 0, "processed": 0, "saved": 0,
                "tutorial_saved": 0, "existing": 0, "tutorial_existing": 0,
                "unavailable": 0, "events": []}

    def report(message):
        progress["updated_at"] = utc_now()
        progress["events"] = [*progress["events"], {"at": progress["updated_at"], "message": message}][-60:]
        write_json(data / PRIVATE_PROGRESS_FILE, progress)

    moved = reclassify_tutorials(directory, tutorial_directory)
    report(f"Classified existing saved PDFs by first-page dimensions; moved {moved:,} tutorials.")
    if classify_only:
        progress["state"] = "Complete"
        report(f"Classification complete. Moved {moved:,} tutorial PDFs to tutorials; no downloads were started.")
        return
    report("Preparing the PDF backup and fetching alternate PDF addresses.")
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
        pending = {pool.submit(save_one, directory, tutorial_directory, contest_id, hosted, urls): contest_id
                   for contest_id, (hosted, urls) in jobs.items()}
        while pending:
            done, _ = wait(pending, timeout=4, return_when=FIRST_COMPLETED)
            last_id = None
            for future in done:
                last_id = pending.pop(future)
                result = future.result()
                progress[result] += 1
                progress["processed"] += 1
            if time.monotonic() - updated >= 6:
                report(f"{progress['processed']:,}/{len(jobs):,} checked; {progress['saved']:,} statements and "
                       f"{progress['tutorial_saved']:,} tutorials newly saved."
                       + (f" Last checked {last_id}." if last_id else ""))
                updated = time.monotonic()

    progress["state"] = "Complete"
    report(f"Finished. {progress['saved']:,} statements and {progress['tutorial_saved']:,} tutorials saved; "
           f"{progress['existing']:,} statements and {progress['tutorial_existing']:,} tutorials already backed up. "
           f"{progress['unavailable']:,} could not be copied.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path(os.environ.get("ICPC_DATA_DIR", "data")))
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--contest", action="append", default=[], help="Check only this contest ID; repeatable.")
    parser.add_argument("--classify-existing-only", action="store_true",
                        help="Move existing landscape saved PDFs into the tutorials directory without downloading.")
    args = parser.parse_args()
    if not 1 <= args.workers <= 16:
        parser.error("--workers must be between 1 and 16")
    data = args.data_dir.resolve()
    directory = data / PRIVATE_DIRECTORY
<<<<<<< HEAD
    tutorial_directory = data / PRIVATE_TUTORIAL_DIRECTORY
=======
    tutorial_directory = data / tutorial_pdf_DIRECTORY
>>>>>>> 3abc7b5 (init)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    tutorial_directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / ".lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("A PDF backup is already running.")
        backup(data, directory, tutorial_directory, args.workers, set(args.contest), args.classify_existing_only)


if __name__ == "__main__":
    main()
