"""Find problemset PDFs published by icpcarchive.github.io for private backup."""

from collections import defaultdict
from difflib import SequenceMatcher
from html.parser import HTMLParser
import re
from urllib.parse import unquote, urljoin, urlsplit

from import_contests import public_request, web_url

BASE = "https://icpcarchive.github.io/"
YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
TOKEN = re.compile(r"[a-z0-9]+")
SKIP = re.compile(r"(?:solution|editorial|testdata|test-data|input|output|statement[-_ ]?sample)", re.I)


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.href = None
        self.text = []
        self.items = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.text = []

    def handle_data(self, data):
        if self.href is not None:
            self.text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.href is not None:
            self.items.append((self.href, " ".join(self.text).strip()))
            self.href = None


def page(url):
    try:
        with public_request(url, Accept="text/html") as response:
            if response.headers.get_content_type() != "text/html":
                return ()
            parser = Links()
            parser.feed(response.read(500_000).decode(
                response.headers.get_content_charset() or "utf-8", errors="replace"))
            return tuple((web_url(urljoin(response.geturl(), href)), label)
                         for href, label in parser.items if web_url(urljoin(response.geturl(), href)))
    except Exception:
        return ()


def words(text):
    return set(TOKEN.findall(unquote(text).lower())) - {"icpc", "contest", "regional", "problems", "problem", "set"}


def similarity(left, right):
    a, b = words(left), words(right)
    if not a or not b:
        return 0.0
    overlap = len(a & b) / len(a | b)
    return overlap * 0.75 + SequenceMatcher(None, " ".join(sorted(a)), " ".join(sorted(b))).ratio() * 0.25


def discover(contests, log=lambda _message: None):
    """Return {contest_id: [PDF URL]} after conservative year/title matching."""
    root = page(BASE)
    categories = [(url, label) for url, label in root
                  if urlsplit(url).netloc == urlsplit(BASE).netloc and url.lower().endswith(".html")]
    editions = []
    visited = set()
    for category_url, category_name in categories:
        if category_url in visited:
            continue
        visited.add(category_url)
        for url, label in page(category_url):
            match = YEAR.search(url + " " + label)
            if match and urlsplit(url).netloc == urlsplit(BASE).netloc:
                editions.append((url, f"{category_name} {label}", int(match[0])))
            elif (urlsplit(url).netloc == urlsplit(BASE).netloc and url.lower().endswith(".html")
                  and url not in visited and len(visited) < 100):
                visited.add(url)
                for nested, nested_label in page(url):
                    nested_match = YEAR.search(nested + " " + nested_label)
                    if nested_match and urlsplit(nested).netloc == urlsplit(BASE).netloc:
                        editions.append((nested, f"{category_name} {nested_label}", int(nested_match[0])))

    by_year = defaultdict(list)
    for contest in contests:
        by_year[int(contest["year"])].append(contest)
    found = defaultdict(list)
    seen = set()
    for url, label, year in editions:
        if url in seen:
            continue
        seen.add(url)
        candidates = sorted(((similarity(f"{item['title']} {item.get('area') or ''}", label), item)
                             for item in by_year.get(year, ())), key=lambda pair: pair[0], reverse=True)
        if not candidates or candidates[0][0] < 0.29:
            continue
        if len(candidates) > 1 and candidates[0][0] - candidates[1][0] < 0.07:
            continue
        contest = candidates[0][1]
        for href, anchor in page(url):
            path = unquote(urlsplit(href).path).lower()
            if urlsplit(href).netloc != urlsplit(BASE).netloc or not path.endswith(".pdf"):
                continue
            if SKIP.search(path + " " + anchor):
                continue
            if href not in found[contest["id"]]:
                found[contest["id"]].append(href)
        log(f"Compared {year} {label.strip()[:90]}: {len(found[contest['id']])} PDF links")
    return dict(found)
