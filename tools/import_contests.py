"""Discover contest editions and verify complete problemset PDF links."""

import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone
from functools import lru_cache
from html.parser import HTMLParser
from ipaddress import ip_address
import json
import os
from pathlib import Path
import re
import socket
import sys
from threading import Lock
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from discovery import CATALOG_FILE, CATALOG_SOURCE, PROGRESS_FILE, area_label, level_key, read_json  # noqa: E402

OFFICIAL_PDFS = {
    "wf-2024": "https://scoreboard.icpc.global/2024/problemset.pdf",
    "wf-2025": "https://worldfinals.icpc.global/problems/2025/problemset.pdf",
    "apc-2025": "https://storage.googleapis.com/files.icpc.jp/championship2025/problemset.pdf",
    "apc-2026": "https://apac.icpc.global/assets/championship/2026/2026-problemset.pdf",
}
EDITION = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
VALID_ID = re.compile(r"[a-z0-9]+(?:[-_][a-z0-9]+)*")
USER_AGENT = "ICPC-Archive/1.0 (public problemset PDF discovery; range requests)"
LAST_REQUEST = {}
HOST_LOCK = Lock()


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write_json(path, value):
    stage = path.with_name(path.name + ".writing")
    stage.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    stage.replace(path)


def web_url(url):
    try:
        parsed = urlsplit(url)
        if (parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.username
                or parsed.password or parsed.port not in (None, 80, 443)):
            return None
        host = parsed.hostname.encode("idna").decode()
        if ":" in host:
            host = f"[{host}]"
        if parsed.port:
            host = f"{host}:{parsed.port}"
        return urlunsplit((parsed.scheme, host, quote(parsed.path, safe="/%:@!$&'()*+,;=-._~"),
                           quote(parsed.query, safe="%&=+/:?@!$'()*;,[]-._~"), ""))
    except (ValueError, UnicodeError):
        return None


def source_urls(contest):
    pdfs, resources, pages = [], [], []
    for item in contest.get("sources", ()):
        if "problemset" not in item.get("roles", ()) or item.get("scope"):
            continue
        contains = item.get("contains", ())
        if contains and "statement" not in contains and "package" not in contains:
            continue
        url = web_url(item.get("url", ""))
        if not url:
            continue
        path = unquote(urlsplit(url).path).lower()
        if re.search(r"\.pdf$", path) and not re.search(r"(practice|solution|editorial|analysis)[-_ .]", path.rsplit("/", 1)[-1]):
            if "github.com/" in url and "/blob/" in url:
                url = url.replace("/blob/", "/raw/", 1)
            state = item.get("url_state")
            priority = 0 if state == "live" else 1 if state not in ("dead", "replaced") else 2
            pdfs.append((priority, url))
            stamp = item.get("as_of", "")
            if priority == 2 and re.fullmatch(r"\d{8,14}", stamp):
                pdfs.append((3, f"https://web.archive.org/web/{stamp}id_/{url}"))
        elif item.get("url_state") == "live":
            resources.append(url)
            if not item.get("judge") and "statement" in contains and not re.search(r"\.(?:zip|gz|rar|7z)$", path):
                pages.append(url)
    urls = list(dict.fromkeys(url for _, url in sorted(pdfs, key=lambda pair: pair[0])))
    if preferred := OFFICIAL_PDFS.get(contest["id"]):
        urls = list(dict.fromkeys([preferred, *urls]))
    return urls, list(dict.fromkeys(pages))[:3], next(iter(resources), None)


def normalise(snapshot):
    rows, groups, candidates = [], [], {}
    seen = set()
    for key, group in sorted(snapshot["series"].items()):
        series = group["series"]
        tier = level_key(series.get("tier"))
        label = " ".join((series.get("name") or key.replace("-", " ").title()).split())
        label = re.sub(r"^(?:ACM(?:\s*[-/]?\s*ICPC)?|ICPC)\s+(?:Programming Contest\s+)?", "", label, flags=re.I)
        label = f"ICPC {label}"
        edition_years = set()
        for contest in group["contests"]:
            contest_id = contest["id"]
            if contest_id in seen or not VALID_ID.fullmatch(contest_id):
                continue
            seen.add(contest_id)
            suffix = contest_id.removeprefix(key + "-") if contest_id.startswith(key + "-") else contest_id
            match = EDITION.search(suffix)
            year = int(match[0]) if match else int(contest["season"])
            edition_years.add(year)
            parts = suffix[match.end():].strip("-_").replace("-", " ") if match else ""
            title = f"{label} {year}" + (f" ({parts.upper() if len(parts) < 4 else parts.title()})" if parts else "")
            official = " ".join((contest.get("name") or "").split())
            if official:
                title = official
            urls, pages, resource = source_urls(contest)
            candidates[contest_id] = (urls, pages)
            existence = "Upcoming" if contest.get("status") == "upcoming" else "Documented"
            row = {
                "id": contest_id, "title": title, "year": year, "region": tier,
                "area": area_label(series.get("region")), "existence": existence,
                "source": f"{CATALOG_SOURCE}contest/{contest_id}.html",
                "pdf_status": "Checking sources" if urls or pages else "PDF not found",
            }
            if official:
                row["official_title"] = official
            if contest.get("date"):
                row["date"] = contest["date"]
            if contest.get("unconfirmed"):
                row["unconfirmed_details"] = contest["unconfirmed"]
            if parent := contest.get("subset_of"):
                row["subset_of"] = parent
            if resource:
                row["problem_source"] = resource
            rows.append(row)
        if edition_years:
            groups.append({"id": key, "title": label, "region": tier, "area": area_label(series.get("region")),
                           "first": min(edition_years), "last": max(edition_years), "years": sorted(edition_years)})
    return rows, groups, candidates


@lru_cache(maxsize=512)
def public_host(host, port):
    addresses = {entry[4][0] for entry in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    return bool(addresses) and all(ip_address(address).is_global for address in addresses)


def check_target(url):
    clean = web_url(url)
    if not clean:
        raise ValueError("Unsupported URL")
    parsed = urlsplit(clean)
    if not public_host(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)):
        raise ValueError("URL did not resolve to a public address")
    return clean


class PublicRedirect(HTTPRedirectHandler):
    max_redirections = 4

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, check_target(newurl))


def public_request(url, **headers):
    clean = check_target(url)
    host = urlsplit(clean).hostname
    with HOST_LOCK:
        now = time.monotonic()
        start = max(now, LAST_REQUEST.get(host, now))
        LAST_REQUEST[host] = start + 0.12
    if start > now:
        time.sleep(start - now)
    request = Request(clean, headers={"Accept-Encoding": "identity", "User-Agent": USER_AGENT, **headers})
    return build_opener(PublicRedirect()).open(request, timeout=6)


@lru_cache(maxsize=8192)
def verify_pdf(url):
    try:
        with public_request(url, Range="bytes=0-1023") as response:
            if response.read(1024).lstrip().startswith(b"%PDF-"):
                return web_url(url)
    except (HTTPError, URLError, OSError, ValueError):
        pass
    return None


class PagePDFs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.href = None
        self.label = []
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.label = []

    def handle_data(self, data):
        if self.href:
            self.label.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.href:
            self.links.append((self.href, " ".join(self.label)))
            self.href = None


@lru_cache(maxsize=2048)
def discover_page_pdfs(url):
    try:
        with public_request(url) as response:
            if response.headers.get_content_type() != "text/html":
                return ()
            parser = PagePDFs()
            parser.feed(response.read(200_000).decode(response.headers.get_content_charset() or "utf-8", errors="replace"))
            base = response.geturl()
    except (HTTPError, URLError, OSError, ValueError, LookupError):
        return ()
    matches = []
    for href, label in parser.links:
        candidate = web_url(urljoin(base, href))
        if not candidate:
            continue
        name = unquote(urlsplit(candidate).path).rsplit("/", 1)[-1].lower()
        hint = name + " " + label.lower()
        if not name.endswith(".pdf") or re.search(r"practice|test.session|sample contest|editorial|solutions?|analysis", hint):
            continue
        if re.search(r"problem[ _-]*set|contest.problems|all problems|full problems|^problems\.pdf", hint):
            matches.append(candidate)
    return tuple(dict.fromkeys(matches))[:8]


def find_pdf(urls, pages):
    checked = set()
    for url in urls:
        checked.add(url)
        if result := verify_pdf(url):
            return result, len(checked)
    for site in pages:
        for url in discover_page_pdfs(site):
            if url in checked:
                continue
            checked.add(url)
            if result := verify_pdf(url):
                return result, len(checked)
    return None, len(checked)


class ImportRun:
    def __init__(self, directory):
        self.directory = directory
        self.progress = {"state": "Running", "total": 0, "processed": 0, "checked": 0,
                         "linked": 0, "events": [], "started_at": utc_now()}

    def log(self, message):
        self.progress["events"].append({"at": utc_now(), "message": message})
        self.progress["events"] = self.progress["events"][-70:]
        self.report()

    def report(self):
        self.progress["updated_at"] = utc_now()
        write_json(self.directory / PROGRESS_FILE, self.progress)

    def run(self, upstream, workers, resume):
        self.log("Fetching the upstream contest and problem-source index.")
        if upstream:
            snapshot = json.loads(upstream.read_text(encoding="utf-8"))
        else:
            request = Request(CATALOG_SOURCE + "catalogue.json", headers={"User-Agent": USER_AGENT})
            with build_opener(PublicRedirect()).open(request, timeout=40) as response:
                snapshot = json.load(response)
        rows, groups, candidates = normalise(snapshot)
        if not rows:
            raise ValueError("The upstream catalogue returned no contests.")
        catalog = {"source": CATALOG_SOURCE, "upstream_generated": snapshot.get("generated"),
                   "contests": rows, "series": groups}
        previous = read_json(self.directory, CATALOG_FILE, {"contests": []}) if resume else {"contests": []}
        verified = {row["id"]: row["pdf_url"] for row in previous["contests"]
                    if row.get("pdf_url") and urlsplit(row["pdf_url"]).hostname not in
                    {"objects.githubusercontent.com", "release-assets.githubusercontent.com"}}
        pending = []
        for row in rows:
            if row["id"] in verified:
                row.update(pdf_url=verified[row["id"]], pdf_status="External PDF")
            elif any(candidates[row["id"]]):
                pending.append(row)
        self.progress.update(total=len(rows), processed=len(rows) - len(pending),
                             linked=sum(bool(row.get("pdf_url")) for row in rows))
        self.log(f"Indexed {len(rows):,} editions in {len(groups):,} series. "
                 f"Checking PDF candidates for {len(pending):,} editions.")
        self.save(catalog)
        pending.sort(key=lambda row: (row["year"], row["id"]), reverse=True)
        links = self.scan(pending, candidates, catalog, workers)
        self.progress["state"] = "Complete"
        self.save(catalog)
        self.log(f"Finished. Verified {links:,} external contest PDFs. "
                 "Editions without a verified PDF are listed in the coverage table.")

    def save(self, catalog):
        catalog["updated_at"] = utc_now()
        write_json(self.directory / CATALOG_FILE, catalog)

    def scan(self, pending, candidates, catalog, workers):
        positions = iter(pending)
        updated = time.monotonic()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            active = {}

            def submit():
                row = next(positions, None)
                if row:
                    active[pool.submit(find_pdf, *candidates[row["id"]])] = row

            for _ in range(workers):
                submit()
            while active:
                done, _ = wait(active, timeout=2, return_when=FIRST_COMPLETED)
                for future in done:
                    row = active.pop(future)
                    url, checked = future.result()
                    self.progress["checked"] += checked
                    self.progress["processed"] += 1
                    if url:
                        row.update(pdf_url=url, pdf_status="External PDF")
                        self.progress["linked"] += 1
                    else:
                        row["pdf_status"] = "Source unavailable" if checked else "PDF not found"
                    submit()
                if time.monotonic() - updated >= 5 or not active:
                    self.save(catalog)
                    self.log(f"Processed {self.progress['processed']:,}/{self.progress['total']:,} editions; "
                             f"{self.progress['linked']:,} PDFs found. "
                             + (f"Checking {next(iter(active.values()))['id']} and other sources." if active else ""))
                    updated = time.monotonic()
        return self.progress["linked"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, default=Path(os.environ.get("ICPC_DATA_DIR", "data")))
    parser.add_argument("--catalogue", type=Path, help="Use a previously downloaded upstream catalogue.")
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--resume", action="store_true", help="Reuse verified PDF links and search the remaining editions.")
    args = parser.parse_args()
    if not 1 <= args.workers <= 32:
        parser.error("--workers must be between 1 and 32")
    args.data_dir.mkdir(parents=True, exist_ok=True)
    run = ImportRun(args.data_dir)
    try:
        run.run(args.catalogue, args.workers, args.resume)
    except (OSError, ValueError, KeyError) as error:
        run.progress["state"] = "Failed"
        run.log(f"Import stopped: {error}")
        raise


if __name__ == "__main__":
    main()
