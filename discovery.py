"""Read the latest discovery files without running a network crawl in web requests."""

import json
from collections import Counter

CATALOG_FILE = ".contest-catalogue.json"
PROGRESS_FILE = ".contest-discovery-progress.json"
MIRROR_PROGRESS_FILE = ".contest-mirror-progress.json"
PRIVATE_PROGRESS_FILE = ".contest-private-progress.json"
PRIVATE_DIRECTORY = ".private-pdfs"
PRIVATE_TUTORIAL_DIRECTORY = ".private-tutorials"
CATALOG_SOURCE = "https://icpc-contest-archive.github.io/contests/"
TIERS = {
    "world-finals": "World Finals",
    "championship": "Super-regional",
    "regional": "Regional",
    "subregional": "Subregional",
}
OPEN_ALIASES = {
    "swerc-2019": "swerc-2019-2020",
    "swerc-2020": "swerc-2020-2021",
    "swerc-2023": "swerc-2023-2024",
}


def read_json(data, name, default):
    try:
        return json.loads((data / name).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def coverage_rows(discovered, local):
    by_id = {row["id"]: row for row in local if not row["sample"]}
    rows = []
    for entry in discovered:
        row = dict(entry)
        hosted = by_id.pop(entry["id"], None) or by_id.pop(OPEN_ALIASES.get(entry["id"]), None)
        if hosted:
            row.update(pdf_status="Hosted PDF", local_id=hosted["id"])
        rows.append(row)
    for row in by_id.values():
        rows.append({"id": row["id"], "title": row["title"], "year": row["year"],
                     "region": row["region"], "existence": "In archive", "pdf_status": "Hosted PDF",
                     "local_id": row["id"]})
    return rows


def coverage_summary(rows):
    return {"existence": dict(Counter(row["existence"] for row in rows)),
            "pdf": dict(Counter(row["pdf_status"] for row in rows))}


def catalog_entries(discovered, local):
    by_id = {row["id"]: row for row in local}
    available_ids = set(by_id) | {row["id"] for row in discovered if row.get("pdf_url") and row["existence"] != "Upcoming"}
    for entry in discovered:
        if entry.get("subset_of") in available_ids:
            continue
        hosted = by_id.get(entry["id"]) or by_id.get(OPEN_ALIASES.get(entry["id"]))
        if hosted:
            hosted.setdefault("area", entry.get("area"))
        elif entry.get("pdf_url") and entry["existence"] != "Upcoming":
            by_id[entry["id"]] = {
                "id": entry["id"], "title": entry["title"], "year": entry["year"],
                "region": entry["region"], "area": entry.get("area"), "sample": 0,
                "pdf_url": entry["pdf_url"], "source": entry["source"],
            }
    return list(by_id.values())


def statement_directory(data):
    nested = data / "statement" / PRIVATE_DIRECTORY
    return nested if nested.is_dir() else data / PRIVATE_DIRECTORY


def tutorial_directory(data):
    named = data / "tutorial"
    return named if named.is_dir() else data / PRIVATE_TUTORIAL_DIRECTORY


def private_pdf_ids(data):
    return {path.stem for path in statement_directory(data).glob("*.pdf")
            if path.is_file() and path.resolve() == path}


def private_tutorial_ids(data):
    return {path.stem for path in tutorial_directory(data).glob("*.pdf")
            if path.is_file() and path.resolve() == path}
