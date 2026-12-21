"""Refresh contest display titles from edition sources without changing IDs."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import json
from pathlib import Path
from urllib.parse import urlsplit

from import_contests import public_request, write_json
from discovery import ARCHIVES_FILE, CATALOG_FILE, CATALOG_SOURCE, read_json
from icpcarchive_source import BASE, edition_name, page_document


@lru_cache(maxsize=1024)
def published_name(url):
    if urlsplit(url).netloc != urlsplit(BASE).netloc:
        return None
    return edition_name(page_document(url)[1])


def apply_title(row, title):
    if not title:
        return False
    changed = row.get("title") != title or row.get("official_title") != title
    row.update(title=title, official_title=title)
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    data = parser.parse_args().data_dir

    with public_request(CATALOG_SOURCE + "catalogue.json") as response:
        upstream = json.load(response)
    names = {row["id"]: " ".join(row["name"].split())
             for group in upstream["series"].values() for row in group["contests"] if row.get("name")}
    path = data / CATALOG_FILE
    if path.is_file():
        catalog = json.loads(path.read_text(encoding="utf-8"))
        changed = sum(apply_title(row, names.get(row["id"])) for row in catalog["contests"])
        write_json(path, catalog)
        print(f"Updated {changed} primary catalog titles.", flush=True)

    supplemental = read_json(data, ARCHIVES_FILE, {})
    with ThreadPoolExecutor(max_workers=8) as pool:
        titles = pool.map(published_name, (row.get("source", "") for row in supplemental.values()))
        changed = sum(apply_title(row, title) for row, title in zip(supplemental.values(), titles))
    if supplemental:
        write_json(data / ARCHIVES_FILE, supplemental)
    print(f"Updated {changed} ICPC Archives titles. Contest IDs were preserved.", flush=True)


if __name__ == "__main__":
    main()
