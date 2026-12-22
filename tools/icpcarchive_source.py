"""Find problemset PDFs published by icpcarchive.github.io for private backup."""

from collections import defaultdict
from difflib import SequenceMatcher
from html.parser import HTMLParser
import re
from urllib.parse import unquote, urljoin, urlsplit

from import_contests import VALID_ID, public_request, web_url
from discovery import area_label, canonical_series_id, ec_online_key

BASE = "https://icpcarchive.github.io/"
YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
TOKEN = re.compile(r"[a-z0-9]+")
SKIP = re.compile(r"(?:solution|editorial|testdata|test-data|input|output|statement[-_ ]?sample)", re.I)


def statement_link(url, label):
    name = unquote(urlsplit(url).path).rsplit("/", 1)[-1]
    hint = name + " " + label
    if not name.lower().endswith(".pdf") or SKIP.search(hint):
        return False
    if re.search(r"tutorial|analysis|notice|rules|scoreboard|ranking|certificate", hint, re.I):
        return False
    return bool(re.search(r"problem[ _-]*set|(?:^|[ _/-])(?:problems|statements)(?:[ _.()-]|$)", hint, re.I))


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.href = None
        self.text = []
        self.items = []
        self.title_tag = None
        self.title_parts = []
        self.headings = {}

    def handle_starttag(self, tag, attrs):
        if tag in {"title", "h1"} and tag not in self.headings:
            self.title_tag = tag
            self.title_parts = []
        attributes = dict(attrs)
        if tag in {"embed", "iframe", "object"}:
            href = attributes.get("data" if tag == "object" else "src")
            if href:
                self.items.append((href, ""))
        if tag == "a":
            self.href = attributes.get("href")
            self.text = []

    def handle_data(self, data):
        if self.title_tag:
            self.title_parts.append(data)
        if self.href is not None:
            self.text.append(data)

    def handle_endtag(self, tag):
        if tag == self.title_tag:
            self.headings[tag] = " ".join("".join(self.title_parts).split())
            self.title_tag = None
        if tag == "a" and self.href is not None:
            self.items.append((self.href, " ".join(self.text).strip()))
            self.href = None


def page_document(url):
    try:
        with public_request(url, Accept="text/html") as response:
            if response.headers.get_content_type() != "text/html":
                return (), {}
            parser = Links()
            parser.feed(response.read(500_000).decode(
                response.headers.get_content_charset() or "utf-8", errors="replace"))
            links = tuple((target, label) for href, label in parser.items
                          if (target := web_url(urljoin(response.geturl(), href))))
            return links, parser.headings
    except (OSError, ValueError, LookupError):
        return (), {}


def page(url):
    return page_document(url)[0]


def edition_name(headings):
    for field in ("h1", "title"):
        title = re.sub(r"\s+[—–|]\s+(?:Problems?|Problem Set|ICPC Archives)$", "",
                       headings.get(field, ""), flags=re.I)
        if title and not re.fullmatch(r"Problems?|Problem Set|ICPC Archives|\d{4}", title, re.I):
            return title
    return None


def problem_groups(links):
    """Return each problem's page or direct PDF in the source problem order."""
    problems = defaultdict(list)
    for url, _ in links:
        path = unquote(urlsplit(url).path)
        if urlsplit(url).netloc != urlsplit(BASE).netloc:
            continue
        match = re.search(r"/problems/([A-Z]|\d+)(?:[ ._-][^/]*)?\.(?:html|pdf)$", path)
        if match and not SKIP.search(path):
            letter = match[1]
            problems[letter].append(url)
    # The edition index is authoritative. Some contests skip a letter or use numbers.
    order = sorted(problems, key=lambda key: (0, int(key)) if key.isdigit() else (1, key))
    return {key: list(dict.fromkeys(problems[key])) for key in order}


def problem_pdf_links(problem_urls):
    for url in problem_urls:
        if urlsplit(url).path.lower().endswith(".pdf"):
            yield url
            continue
        for target, _ in page(url):
            if (urlsplit(target).netloc == urlsplit(BASE).netloc
                    and urlsplit(target).path.lower().endswith(".pdf")
                    and not re.search(r"tutorial|solution|editorial|notice", unquote(target), re.I)):
                yield target


def words(text):
    return set(TOKEN.findall(unquote(text).lower())) - {"icpc", "acm", "archives", "the", "contest", "regional", "problems", "problem", "set"}


def similarity(left, right):
    a, b = words(left), words(right)
    if not a or not b:
        return 0.0
    overlap = len(a & b) / len(a | b)
    return overlap * 0.75 + SequenceMatcher(None, " ".join(sorted(a)), " ".join(sorted(b))).ratio() * 0.25



def location_slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def edition_id(url, year, title):
    """Prefer a location in the title and keep division qualifiers before the year."""
    parts = unquote(urlsplit(url).path).strip("/").split("/")
    edition_index = next((i for i, part in enumerate(parts) if YEAR.search(part)), None)
    if edition_index is None:
        return None
    edition = re.sub(r"\.(?:html|pdf)$", "", parts[edition_index], flags=re.I)
    wording = YEAR.sub("", edition).lower()
    descriptors = f"{wording} {title.lower()}"
    edition_part = re.search(r"[-_ ](iv|iii|ii|i)$", wording)
    if edition_part:
        wording = wording[:edition_part.start()]
    division = re.search(r"\bdiv(?:ision)?[ ._-]*(\d+)\b", descriptors)
    wording = re.sub(r"\bdiv(?:ision)?[ ._-]*\d+\b", "", wording)
    wording = re.sub(r"\b(?:the|acm|icpc|programming|regional|contest)\b", "", wording)
    location = location_slug(wording)
    if edition_index:
        # The containing series identifies the city on many of the regional pages.
        # Prefer it only when it is also named in the contest title.
        series = location_slug(parts[edition_index - 1])
        title_slug = f"-{location_slug(title)}-"
        if series and f"-{series}-" in title_slug:
            location = series
        elif not location:
            location = series
    if not location:
        return None
    modifiers = []
    for pattern, label in (
        (r"\bon[ -]?line\b", "online"),
        (r"\bon[ -]?site\b", "onsite"),
        (r"\b(?:prelim(?:inary|inaries)?|qualification|qualifier)\b", "qualifier"),
        (r"\binvitational\b", "invitational"),
    ):
        if re.search(pattern, descriptors) and f"-{label}-" not in f"-{location}-":
            modifiers.append(label)
    if division:
        modifiers.append(f"div-{division[1]}")
    if edition_part:
        modifiers.append(edition_part[1])
    suffix = "-" + "-".join([*modifiers, str(year)])
    result = location[:80 - len(suffix)].rstrip("-") + suffix
    return result if VALID_ID.fullmatch(result) else None



def edition_link(url, label):
    path = unquote(urlsplit(url).path)
    if urlsplit(url).netloc != urlsplit(BASE).netloc or not YEAR.search(path):
        return False
    if path.lower().endswith(".pdf"):
        return statement_link(url, label)
    return bool(re.search(r"/[^/]*(?:19|20)\d{2}[^/]*/(?:problems/)?index\.html$", path, re.I))


def edition_index(root):
    """Follow child indexes, including European subregional series."""
    pending = [(BASE, "ICPC Archives", root)]
    visited = {BASE, urljoin(BASE, "index.html")}
    editions = []
    while pending:
        parent, series, links = pending.pop(0)
        directory = urlsplit(parent).path.rsplit("/", 1)[0] + "/"
        for url, label in links:
            parsed = urlsplit(url)
            if parsed.netloc != urlsplit(BASE).netloc or url in visited or not parsed.path.startswith(directory):
                continue
            if edition_link(url, label):
                visited.add(url)
                match = YEAR.search(parsed.path)
                editions.append((url, f"{series} {label}", int(match[0])))
            elif parsed.path.endswith("/index.html") and len(visited) < 1600:
                visited.add(url)
                pending.append((url, label, page(url)))
    return editions


def discover(contests, log=lambda _message: None, missing=None, outcomes=None):
    """Find PDF sources for known editions, or fill the missing-edition mapping."""
    root = page(BASE)
    if not root:
        raise RuntimeError("Could not read the ICPC Archives index.")
    if missing is not None:
        editions = edition_index(root)
    else:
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
        if contest.get("year"):
            by_year[int(contest["year"])].append(contest)
    by_id = {row["id"]: row for row in contests}
    occupied = {key for row in contests for key in (row["id"], row.get("display_id")) if key}
    by_source = {row["source"]: row for row in contests
                 if row.get("source", "").startswith(BASE)}
    if outcomes is None:
        outcomes = {}
    found = defaultdict(list)
    seen = set()
    for url, label, year in editions:
        if url in seen:
            continue
        seen.add(url)
        title_hint = YEAR.sub("", label) if missing is not None else label
        def match_title(item):
            known = item["title"]
            if missing is not None:
                known = YEAR.sub("", known)
            else:
                known += f" {item.get('area') or ''}"
            return similarity(known, title_hint)

        candidates = sorted(((match_title(item), item)
                             for item in by_year.get(year, ())), key=lambda pair: pair[0], reverse=True)
        threshold = 0.65 if missing is not None else 0.29
        matched = candidates and candidates[0][0] >= threshold
        direct = None
        if missing is not None:
            direct = by_id.get(ec_online_key(label, year) or canonical_series_id(url, year)) or by_source.get(url)
        if not direct and matched and len(candidates) > 1 and candidates[0][0] - candidates[1][0] < 0.07:
            outcomes[url] = {"title": label, "status": "ambiguous match"}
            continue
        existing = direct or (candidates[0][1] if matched else None)
        if missing is not None and existing and existing.get("has_statement"):
            outcomes[url] = {"id": existing["id"], "status": "already available"}
            continue
        if not matched and missing is None:
            continue
        links = []
        edition_links, headings = (), {}
        path = unquote(urlsplit(url).path)
        if statement_link(url, label) if missing is not None else (path.lower().endswith(".pdf") and not SKIP.search(path + " " + label)):
            links.append(url)
        elif not path.lower().endswith(".pdf"):
            edition_links, headings = page_document(url)
            for href, anchor in edition_links:
                pdf_path = unquote(urlsplit(href).path)
                if missing is not None:
                    if statement_link(href, anchor):
                        links.append(href)
                    continue
                if (urlsplit(href).netloc == urlsplit(BASE).netloc
                        and pdf_path.lower().endswith(".pdf") and not SKIP.search(pdf_path + " " + anchor)):
                    links.append(href)
        links = list(dict.fromkeys(links))
        if missing is not None:
            parts = path.strip("/").split("/")
            edition = next((part for part in parts if YEAR.search(part)), "")
            problems = problem_groups(edition_links)
            if not problems:
                for index, _ in edition_links:
                    if index == urljoin(url, "problems/index.html"):
                        problems = problem_groups(page(index))
                        break
            if not edition or not (links or problems):
                outcomes[url] = {"title": label, "status": "no booklet or ordered problem list"}
                continue
            title = " ".join(label.removeprefix("ICPC Archives ").split())
            if not words(YEAR.sub("", title)):
                title = edition.replace("-", " ").replace("_", " ")
            official = edition_name(headings)
            title = official or title
            key = existing["id"] if existing else edition_id(url, year, title)
            if not key or key in missing or (not existing and key in occupied):
                outcomes[url] = {"title": title, "status": "ID needs review", "id": key}
                continue
            level = "regional"
            if "world finals" in title.lower():
                level = "world-finals"
            elif re.search(r"championship|continent final|eurasia final", title, re.I):
                level = "regional-finals"
            missing[key] = {
                "title": official or (existing["title"] if existing else title),
                **({"official_title": official} if official else {}),
                "year": year, "region": existing["region"] if existing else level,
                "area": existing.get("area") if existing else area_label(parts[0].replace("-", " ")),
                "source": url, "urls": links, "problems": problems,
                "file_id": existing.get("display_id", key) if existing else key,
            }
        else:
            contest_id = candidates[0][1]["id"]
            found[contest_id] = list(dict.fromkeys([*found[contest_id], *links]))
            log(f"Compared {year} {label.strip()[:90]}: {len(links)} PDF links")
    return dict(found)
