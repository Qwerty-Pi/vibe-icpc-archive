"""Read the latest discovery files without running a network crawl in web requests."""

import json
from collections import Counter

CATALOG_FILE = ".contest-catalogue.json"
PROGRESS_FILE = ".contest-discovery-progress.json"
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
