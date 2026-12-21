"""Mirror verified contest PDFs with an explicit redistribution notice."""

import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time

from pypdf import PdfReader

from import_contests import CATALOG_FILE, VALID_ID, public_request, utc_now, write_json
from discovery import MIRROR_PROGRESS_FILE, OPEN_ALIASES, read_json

MAX_BYTES = 25 * 1024 * 1024
LICENSE_NOTICE = re.compile(
    r"(?:this (?:work|document|problem\s*set|booklet)|(?:the|these) problem statements)"
    r"\s+(?:is|are)\s+(?:licensed|distributed|released)\s+under\s+(?:an?\s+|the\s+)?"
    r"Creative\s+Commons\s*[^\w]*Attribution(?:[\W_]+Share[\W_]*Alike)?\s+"
    r"(4\.0|3\.0)(?:\s+(?:International|Unported))?",
    re.I,
)


def redistribution_license(reader):
    cover = " ".join((page.extract_text() or "") for page in reader.pages[:2])
    cover = re.sub(r"[\s\x00-\x1f]+", " ", cover)
    match = LICENSE_NOTICE.search(cover)
    if not match or re.search(r"all rights reserved|(?:except|excluding).{0,90}(?:copyright|license|logo)", cover, re.I):
        return None
    slug = "by-sa" if re.search("Share", match[0], re.I) else "by"
    version = match[1]
    return {
        "license": f"CC {slug.upper()} {version}",
        "license_url": f"https://creativecommons.org/licenses/{slug}/{version}/",
    }


def mirror(directory, entry, publisher):
    contest_id = entry["id"]
    if not VALID_ID.fullmatch(contest_id):
        return "unavailable"
    pdf_path = directory / f"{contest_id}.pdf"
    sidecar = directory / f"{contest_id}.json"
    if pdf_path.exists():
        return "existing"
    stage = None
    try:
        start = time.monotonic()
        with public_request(publisher["url"] if publisher else entry["pdf_url"]) as response:
            length = response.headers.get("Content-Length")
            if length and int(length) > MAX_BYTES:
                return "unavailable"
            received = 0
            with tempfile.NamedTemporaryFile(dir=directory, prefix=".mirror-", delete=False) as target:
                stage = Path(target.name)
                while chunk := response.read(128 * 1024):
                    received += len(chunk)
                    if received > MAX_BYTES or time.monotonic() - start > 45:
                        return "unavailable"
                    target.write(chunk)
        with stage.open("rb") as stream:
            if not stream.read(1024).lstrip().startswith(b"%PDF-"):
                return "unavailable"
            stream.seek(0)
            reader = PdfReader(stream)
            if reader.is_encrypted or not reader.pages:
                return "unavailable"
            license_terms = publisher or redistribution_license(reader)
        if not license_terms:
            return "unconfirmed"
        write_json(sidecar, {"url": entry.get("pdf_url"), "id": contest_id,
                            "credit": entry["title"] + " organizers and problem authors",
                            **license_terms, "title": entry["title"],
                            "region": entry["region"], "year": entry["year"]})
        os.link(stage, pdf_path)
        return "mirrored"
    except FileExistsError:
        return "existing"
    except Exception:
        return "unavailable"
    finally:
        if stage:
            stage.unlink(missing_ok=True)


def existing_pdfs(data):
    database = data / ".archive.sqlite3"
    if not database.is_file():
        return set()
    with sqlite3.connect(database) as db:
        return {contest_id for contest_id, relative in db.execute("SELECT id, path FROM contests")
                if (data / relative).is_file()}


def mirror_selected(data, workers, selected, publisher_only):
    catalog = read_json(data, CATALOG_FILE, {"contests": []})
    if not catalog["contests"]:
        raise SystemExit("Run contest discovery before mirroring PDFs.")
    current = existing_pdfs(data)
    manifest = Path(__file__).resolve().parents[1] / "data" / "publisher-licenses.json"
    publishers = {row["id"]: row for row in json.loads(manifest.read_text(encoding="utf-8"))}
    entries = [row for row in catalog["contests"]
               if (row.get("pdf_url") or row["id"] in publishers)
               and (not publisher_only or row["id"] in publishers)
               and row["existence"] != "Upcoming" and not row.get("subset_of")
               and row["id"] not in current and OPEN_ALIASES.get(row["id"]) not in current
               and (not selected or row["id"] in selected)]
    entries.sort(key=lambda row: (row["year"], row["id"]), reverse=True)
    directory = data / "mirrors"
    directory.mkdir(exist_ok=True)
    progress = {"state": "Running", "total": len(entries), "processed": 0, "mirrored": 0,
                "unconfirmed": 0, "unavailable": 0, "existing": 0, "events": []}

    def report(message):
        progress["updated_at"] = utc_now()
        progress["events"] = [*progress["events"], {"at": progress["updated_at"], "message": message}][-45:]
        write_json(data / MIRROR_PROGRESS_FILE, progress)

    earlier = read_json(data, MIRROR_PROGRESS_FILE, {})
    if earlier.get("state") == "Complete":
        report(f"Previous pass checked {earlier['processed']:,} PDFs and mirrored {earlier['mirrored']:,}.")
    report(f"Checking redistribution notices for {len(entries):,} externally hosted PDFs.")
    updated = time.monotonic()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        active = {pool.submit(mirror, directory, entry, publishers.get(entry["id"])): entry["id"] for entry in entries}
        while active:
            done, _ = wait(active, timeout=4, return_when=FIRST_COMPLETED)
            for future in done:
                contest_id = active.pop(future)
                outcome = future.result()
                progress[outcome] += 1
                progress["processed"] += 1
                if outcome == "mirrored":
                    report(f"Mirrored {contest_id} with its published license.")
            if time.monotonic() - updated >= 6:
                report(f"Checked {progress['processed']:,}/{len(entries):,} PDFs; "
                       f"{progress['mirrored']:,} mirrored so far.")
                updated = time.monotonic()
    progress["state"] = "Complete"
    report(f"Mirrored {progress['mirrored']:,} PDFs. "
           f"{progress['unconfirmed']:,} remain external because a redistribution notice was not verified; "
           f"{progress['unavailable']:,} could not be downloaded or parsed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path(os.environ.get("ICPC_DATA_DIR", "data")))
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--publisher-licenses", action="store_true", help="Check only booklets with documented publisher permission.")
    parser.add_argument("--contest", action="append", default=[], help="Check only a specified catalog ID; repeatable.")
    args = parser.parse_args()
    if not 1 <= args.workers <= 16:
        parser.error("--workers must be between 1 and 16")
    mirror_selected(args.data_dir, args.workers, set(args.contest), args.publisher_licenses)


if __name__ == "__main__":
    main()
