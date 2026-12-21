"""Read the latest discovery files without running a network crawl in web requests."""

import json
from collections import Counter

ARCHIVES_FILE = ".icpcarchives-editions.json"
CATALOG_FILE = ".contest-catalogue.json"
PROGRESS_FILE = ".contest-discovery-progress.json"
MIRROR_PROGRESS_FILE = ".contest-mirror-progress.json"
PRIVATE_PROGRESS_FILE = ".contest-private-progress.json"
STATEMENT_DIRECTORY = "statement"
TUTORIAL_DIRECTORY = "tutorial"
STATEMENT_DIRECTORIES = (STATEMENT_DIRECTORY, "statement/.private-pdfs", ".private-pdfs")
TUTORIAL_DIRECTORIES = (TUTORIAL_DIRECTORY, ".private-tutorials")
CATALOG_SOURCE = "https://icpc-contest-archive.github.io/contests/"
LEVEL_LABELS = {
    "world-finals": "World Finals",
    "regional-finals": "Regional Finals",
    "regional": "Regional",
    "subregional": "Subregional",
    "practice": "Practice",
}


def level_key(value):
    key = "-".join(str(value or "").strip().lower().split())
    if key in {"championship", "super-regional"}:
        return "regional-finals"
    return key if key in LEVEL_LABELS else "practice"


OPEN_ALIASES = {
    "swerc-2019": "swerc-2019-2020",
    "swerc-2020": "swerc-2020-2021",
    "swerc-2023": "swerc-2023-2024",
}


def read_json(data, name, default):
    try:
        result = json.loads((data / name).read_text(encoding="utf-8"))
        if name == CATALOG_FILE:
            extra = read_json(data, ARCHIVES_FILE, {})
            contests = result.setdefault("contests", [])
            existing = {row["id"]: row for row in contests}
            for key, row in extra.items():
                if key in existing:
                    existing[key].update({field: row[field] for field in ("source", "pdf_status", "problem_pdf_sources")
                                          if field in row})
                else:
                    contests.append(row)
            for section in ("contests", "series"):
                for item in result.get(section, []):
                    item["region"] = level_key(item.get("region"))
        return result
    except FileNotFoundError:
        if name == CATALOG_FILE:
            return {**default, "contests": list(read_json(data, ARCHIVES_FILE, {}).values())}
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


def saved_files(data, directories, pattern):
    for directory in directories:
        for path in (data / directory).glob(pattern):
            if path.is_file() and path.resolve() == path:
                yield path


def statement_pdf_ids(data):
    return {path.stem for path in saved_files(data, STATEMENT_DIRECTORIES, "*.pdf")}


def tutorial_pdf_ids(data):
    return {path.stem for path in saved_files(data, TUTORIAL_DIRECTORIES, "*.pdf")}
