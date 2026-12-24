"""Read the latest discovery files without running a network crawl in web requests."""

import json
import re
from collections import Counter
from pathlib import Path
from urllib.parse import unquote, urlsplit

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


AREA_ALIASES = {
    "africa & arab": "Africa & Arab",
    "africa and arab": "Africa & Arab",
    "asia east": "Asia East",
    "asia east continent": "Asia East",
}


def area_label(value):
    if not value:
        return value
    label = " ".join(value.split())
    return AREA_ALIASES.get(label.casefold(), label)



TITLE_EVIDENCE_FILE = ".contest-title-evidence.json"


def official_title_evidence(data):
    verified = read_json(data, TITLE_EVIDENCE_FILE, {})
    curated = read_json(Path(__file__).resolve().parent / "data", "contest-title-sources.json", {})
    return {**verified, **curated}



def ec_online_key(title, year):
    """ICPC Archives and the primary catalog spell these editions differently."""
    match = re.search(r"\bAsia (?:East Continent|EC Regionals) Online Contest \((I|II)\)$", title, re.I)
    if match and year:
        part = 1 if match[1].upper() == "I" else 2
        return f"asia-east-online-{part}-{year}"
    return None


def canonical_series_id(url, year):
    path = unquote(urlsplit(url).path).casefold()
    if path.startswith("/northern-eurasia/icpc-northern-eurasia-finals/") and "2020" in path and "onsite" in path:
        return "nerc-2020"
    if path.startswith("/asia-east-continent/xi-an/"):
        return f"xian-{year}"
    if path.startswith("/icpc-world-finals/"):
        return f"wf-{year}"
    if "/benelux-algorithm-programming-contest/" in path:
        series = "bapc-prelims" if re.search(r"prelim|qualif|voorronde", path) else "bapc"
        return f"{series}-{year}"
    for folder, series in {
        "german-collegiate-programming-contest": "gcpc",
        "nordic-collegiate-programming-contest": "nordic",
    }.items():
        if f"/{folder}/" in path:
            return f"{series}-{year}"
    for section, series in {
        "central-europe": "cerc",
        "northwestern-europe": "nwerc",
        "southeastern-europe": "seerc",
        "southwestern-europe": "swerc",
    }.items():
        if re.match(rf"^/europe/{section}/[^/]*(?:19|20)\d{{2}}[^/]*/", path):
            return f"{series}-{year}"
    return None


def read_json(data, name, default):
    try:
        result = json.loads((data / name).read_text(encoding="utf-8"))
    except FileNotFoundError:
        result = default
    if name != CATALOG_FILE:
        return result

    result = {**result, "contests": list(result.get("contests", []))}
    extra = read_json(data, ARCHIVES_FILE, {})
    contests = result["contests"]
    existing = {row["id"]: row for row in contests}
    for key, row in extra.items():
        online = ec_online_key(row["title"], row.get("year"))
        canonical = online or canonical_series_id(row.get("source", ""), row.get("year"))
        if canonical in existing and canonical != key:
            primary = existing[canonical]
            primary.setdefault("document_aliases", []).append(key)
            if online:
                primary["region"] = "subregional"
            if row.get("pdf_url") and not primary.get("pdf_url"):
                primary.update(pdf_url=row["pdf_url"], pdf_status=row["pdf_status"])
        elif key in existing:
            primary = existing[key]
            primary.update({field: row[field] for field in ("source", "pdf_status", "problem_pdf_sources", "official_title")
                                  if field in row})
        else:
            contests.append(row)
            continue
        if row.get("date") and not primary.get("date"):
            primary["date"] = row["date"]
    edition_aliases = read_json(Path(__file__).resolve().parent / "data", "asia-pacific-edition-aliases.json", {})
    by_id = {row["id"]: row for row in contests}
    collapsed = set()
    for alias, canonical in edition_aliases.items():
        primary, duplicate = by_id.get(canonical), by_id.get(alias)
        if not primary or not duplicate:
            continue
        primary.setdefault("document_aliases", []).append(alias)
        if duplicate.get("pdf_url") and not primary.get("pdf_url"):
            primary.update(pdf_url=duplicate["pdf_url"], pdf_status=duplicate["pdf_status"])
        if duplicate.get("date") and not primary.get("date"):
            primary["date"] = duplicate["date"]
        collapsed.add(alias)
    result["contests"] = [row for row in contests if row["id"] not in collapsed]

    titles = official_title_evidence(data)
    for section in ("contests", "series"):
        for item in result.get(section, []):
            item["region"] = level_key(item.get("region"))
            item["area"] = area_label(item.get("area"))
            if section == "contests" and item["id"] in titles:
                item["official_title"] = titles[item["id"]]["title"]
            if item.get("official_title"):
                item["title"] = item["official_title"]
    return result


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
            if entry.get("date") and not hosted.get("date"):
                hosted["date"] = entry["date"]
            if entry.get("official_title") and not hosted.get("sample"):
                hosted["title"] = entry["official_title"]
        elif entry.get("pdf_url") and entry["existence"] != "Upcoming":
            by_id[entry["id"]] = {
                "id": entry["id"], "title": entry["title"], "year": entry["year"],
                "region": entry["region"], "area": entry.get("area"), "sample": 0,
                "pdf_url": entry["pdf_url"], "source": entry["source"], "date": entry.get("date"),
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
