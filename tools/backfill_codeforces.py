"""Find missing statements and editorials in the public Codeforces Gym catalog."""

import argparse
from collections import defaultdict, Counter
from concurrent.futures import ThreadPoolExecutor
import fcntl
from pathlib import Path
import json
import re
import shutil
import sqlite3
from tempfile import NamedTemporaryFile
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import unquote, urlsplit

from pypdf import PdfReader

from import_contests import VALID_ID, public_request, write_json
from backup_contests import DISK_RESERVE, MAX_BYTES
from discovery import CATALOG_FILE, CATALOG_SOURCE, read_json, statement_pdf_ids, tutorial_pdf_ids
from icpcarchive_source import Links

CF = "https://codeforces.com"
REPORT = ".codeforces-backfill.json"
YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
GYM = re.compile(r"/gym/(\d+)(?:/|$)")
GENERIC = set("the acm icpc asia east continent regional regionals contest programming final championship".split())


def read_public_json(url, limit=16 * 1024 * 1024):
    with public_request(url) as response:
        return json.loads(response.read(limit))


def gym_id(url):
    parsed = urlsplit(url)
    if parsed.hostname not in {"codeforces.com", "www.codeforces.com"}:
        return None
    match = GYM.match(parsed.path)
    return match[1] if match else None


def title_key(title):
    title = re.sub(r"\s*\(The \d+(?:st|nd|rd|th) Universal Cup[^()]*\)\s*$", "", title, flags=re.I)
    title = re.sub(r"\b((?:19|20)\d{2})[-–](?:19|20)\d{2}\b", r"\1", title)
    key = tuple(word for word in re.findall(r"[^\W_]+", title.casefold()) if word not in GENERIC)
    return tuple(sorted(key))


def missing_editions(data, area):
    statements, tutorials = statement_pdf_ids(data), tutorial_pdf_ids(data)
    renamed = {}
    local = set()
    database = data / ".archive.sqlite3"
    if database.is_file():
        with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as db:
            renamed = dict(db.execute("SELECT source_id, current_id FROM contest_renames"))
            local = {key for key, path in db.execute("SELECT id, path FROM contests WHERE sample = 0")
                     if (data / path).is_file() and not Path(path).parts[0].startswith(("tutorial", ".private-tutorial"))}
    for row in read_json(data, CATALOG_FILE, {"contests": []})["contests"]:
        if (area and row.get("area") != area) or row.get("existence") == "Upcoming":
            continue
        key = renamed.get(row["id"], row["id"])
        linked = {row["id"], key, *row.get("document_aliases", ())}
        if VALID_ID.fullmatch(key) and not (linked & (statements | local) or row.get("pdf_url")):
            yield row, key, bool(linked & tutorials)


def classify_link(url, label, contest):
    parsed = urlsplit(url)
    if parsed.hostname != "codeforces.com" or gym_id(url) != contest:
        return None
    if f"/gym/{contest}/attachments/download/" not in parsed.path:
        return None
    hint = unquote(parsed.path.rsplit("/", 1)[-1]) + " " + label
    if re.search(r"editorial|tutorial|solution|analysis", hint, re.I):
        return "tutorial"
    if re.search(r"statement|problem[ _-]*set", hint, re.I):
        return "statement"
    return None


def contest_documents(contest):
    from urllib.parse import urljoin

    url = f"{CF}/gym/{contest}"
    with public_request(url) as response:
        parser = Links()
        parser.feed(response.read(1_500_000).decode("utf-8", errors="replace"))
    links = defaultdict(list)
    for href, label in parser.items:
        target = urljoin(url, href)
        if kind := classify_link(target, label, contest):
            links[kind].append((target, label))
    return {kind: list(dict.fromkeys(url for url, _ in sorted(
        items, key=lambda item: not re.search(r"\ben\b|english", item[1], re.I)
    ))) for kind, items in links.items()}


def save_pdf(url, target):
    if target.is_file():
        return "existing"
    if shutil.disk_usage(target.parent).free < DISK_RESERVE + MAX_BYTES:
        return "insufficient disk space"
    staged = None
    try:
        with public_request(url) as response:
            with NamedTemporaryFile(dir=target.parent, prefix=".codeforces-", delete=False) as output:
                staged = Path(output.name)
                size = 0
                started = monotonic()
                while chunk := response.read(128 * 1024):
                    if not size and not chunk.lstrip().startswith(b"%PDF-"):
                        return "not a PDF"
                    size += len(chunk)
                    if size > MAX_BYTES or monotonic() - started > 60:
                        return "PDF exceeds download limit"
                    output.write(chunk)
        with staged.open("rb") as source:
            pdf = PdfReader(source)
            if pdf.is_encrypted or not len(pdf.pages):
                return "unreadable PDF"
        target.hardlink_to(staged)
        return "saved"
    except HTTPError as error:
        return f"HTTP {error.code}"
    except FileExistsError:
        return "existing"
    except Exception as error:
        return type(error).__name__
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def backfill(data, row, key, has_tutorial, gym_index, source_rows, verified):
    confirmed = verified.get(row["id"], {})
    reference_sources = source_rows.get(row["id"], ())
    source_urls = [row.get("problem_source") or "", row.get("source") or ""]
    source_urls.extend(item.get("url", "") for item in reference_sources)
    linked = {match for url in source_urls if (match := gym_id(url))}
    match_title = row["title"]
    if not YEAR.search(match_title):
        match_title += f" {row['year']}"
    matches = {confirmed["gym"]} if confirmed else linked or set(gym_index.get(title_key(match_title), ()))
    info = {"title": row["title"], "gyms": sorted(matches)}
    if len(matches) != 1:
        info["status"] = "ambiguous Gym match" if matches else "no verified Gym match"
        return key, info
    gym = next(iter(matches))
    info["source"] = f"{CF}/gym/{gym}"
    documents = defaultdict(list)
    try:
        documents.update(contest_documents(gym))
    except HTTPError as error:
        info["page_error"] = f"HTTP {error.code}"
    except (OSError, ValueError) as error:
        info["page_error"] = type(error).__name__
    for item in reference_sources:
        url = item.get("url", "")
        if not item.get("scope") and (kind := classify_link(url, "", gym)):
            if url not in documents[kind]:
                documents[kind].append(url)
    info["documents"] = {}
    for kind, folder in (("statement", ".private-pdfs"), ("tutorial", "tutorial")):
        if kind == "tutorial" and has_tutorial:
            continue
        target = data / folder / f"{key}.pdf"
        attempts = {}
        urls = dict.fromkeys([*confirmed.get(kind, ()), *documents.get(kind, ())])
        for url in urls:
            result = save_pdf(url, target)
            attempts[url] = result
            if result in {"saved", "existing"}:
                break
        info["documents"][kind] = attempts
    info["status"] = "checked"
    return key, info


def run(data, workers, rows):
    print(f"Checking {len(rows)} contests with no statement PDF.", flush=True)
    listing = read_public_json(f"{CF}/api/contest.list?gym=true")
    if listing.get("status") != "OK":
        raise SystemExit(f"Codeforces Gym listing unavailable: {listing.get('comment', 'unknown error')}")
    gyms = defaultdict(list)
    for contest in listing["result"]:
        if contest.get("phase") == "FINISHED" and re.search(r"\bicpc\b", contest["name"], re.I):
            gyms[title_key(contest["name"])].append(str(contest["id"]))
    upstream = read_public_json(CATALOG_SOURCE + "catalogue.json")
    sources = {row["id"]: row.get("sources", ()) for group in upstream["series"].values()
               for row in group["contests"]}
    for folder in (".private-pdfs", "tutorial"):
        (data / folder).mkdir(mode=0o700, exist_ok=True)
    verified = read_json(Path(__file__).resolve().parents[1] / "data", "codeforces-documents.json", {})
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = dict(pool.map(lambda job: backfill(data, *job, gyms, sources, verified), rows))
    previous = read_json(data, REPORT, {})
    write_json(data / REPORT, {**previous, **results})
    evidence_path = ".statement-research-sources.json"
    evidence = read_json(data, evidence_path, {})
    source_ids = {key: row["id"] for row, key, _ in rows}
    for key, result in results.items():
        for url, outcome in result.get("documents", {}).get("statement", {}).items():
            if outcome == "saved":
                evidence[source_ids[key]] = url
                break
    write_json(data / evidence_path, evidence)
    print(dict(Counter(value["status"] for value in results.values())))
    print("Page errors:", dict(Counter(row["page_error"] for row in results.values() if "page_error" in row)))
    print("Downloads:", dict(Counter(result for row in results.values()
                                  for answers in row.get("documents", {}).values() for result in answers.values())))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    parser.add_argument("--all-regions", action="store_true", help="Search every area, rather than just Asia East.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--export-inventory", action="store_true", help="Print pending editions as JSON.")
    mode.add_argument("--inventory", type=Path, help="Read a pending edition list from another archive.")
    args = parser.parse_args()
    data = args.data_dir.resolve()
    rows = (json.loads(args.inventory.read_text(encoding="utf-8")) if args.inventory
            else list(missing_editions(data, None if args.all_regions else "Asia East")))
    if any(not VALID_ID.fullmatch(key) for _, key, _ in rows):
        parser.error("Inventory includes an invalid contest ID.")
    if args.export_inventory:
        print(json.dumps(rows, ensure_ascii=False))
        return
    data.mkdir(parents=True, exist_ok=True)
    with (data / ".codeforces-backfill.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(data, args.workers, rows)


if __name__ == "__main__":
    main()
