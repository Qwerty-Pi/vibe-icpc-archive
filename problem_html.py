"""Extract and cache a readable HTML transcription of a problem's PDF pages."""

import re
from functools import lru_cache
from hashlib import sha256
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile
from textwrap import dedent
from xml.etree import ElementTree

from markupsafe import Markup

from problem_figures import FIGURE_NUMBER

SECTION = re.compile(
    r"(?:input(?: and output)?|output|constraints|notes?|explanation|"
    r"(?:sample|example)\s+(?:input|output)(?:\s+\d+)?|"
    r"(?:input|output)\s+(?:sample|example)(?:\s+\d+)?)\s*:?",
    re.IGNORECASE,
)
SAMPLE_HEADING = re.compile(
    r"(?:sample|example)\s+(input|output)(?:\s+(\d+))?|"
    r"(input|output)\s+(?:sample|example)(?:\s+(\d+))?", re.IGNORECASE
)
TERM = r"(?:[A-Za-z]|\d+)(?:\^(?:\d+|[A-Za-z]))?"
RELATION = r"<=|>=|!=|[≤≥≠<>]"
COMPARISON = re.compile(rf"(?<![\w.]){TERM}(?:\s*(?:{RELATION})\s*{TERM})+(?![\w.])")
OPERATORS = {"≤": r"\le ", "≥": r"\ge ", "≠": r"\ne ", "<=": r"\le ", ">=": r"\ge ", "!=": r"\ne "}
BLOCK_TAGS = {"h3", "p", "pre"}
LIST_TAGS = {"ul", "ol"}
SAMPLE_MARKER = re.compile(r"<sample>(" + FIGURE_NUMBER.pattern + r")</sample>")


def math_text(text):
    def format_comparison(match):
        expression = re.sub(RELATION, lambda operator: OPERATORS.get(operator[0], operator[0]), match[0])
        expression = re.sub(r"\^(\w+)", r"^{\1}", expression)
        return r"\(" + expression + r"\)"

    return escape(COMPARISON.sub(format_comparison, text))


def transcribe(pdf, start, end, label):
    blocks, lines = [], []
    sample = False

    def flush():
        if not lines:
            return
        if sample:
            text = dedent("\n".join(lines)).strip("\n")
            if text:
                blocks.append("<pre>" + escape(text) + "</pre>")
        else:
            blocks.append("<p>" + math_text(" ".join(line.strip() for line in lines)) + "</p>")
        lines.clear()

    for number in range(start, end):
        page = pdf.pages[number]
        if page.get_contents() is None:
            continue
        text = page.extract_text(extraction_mode="layout") or ""
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped:
                if sample and lines:
                    lines.append("")
                else:
                    flush()
                continue
            if re.fullmatch(rf"Problem\s+{label}(?:[.:\-–].*)?", stripped, re.IGNORECASE):
                continue
            if SECTION.fullmatch(stripped):
                flush()
                heading = stripped.rstrip(":")
                blocks.append("<h3>" + escape(heading) + "</h3>")
                words = heading.lower().split()
                sample = "sample" in words or "example" in words
            else:
                lines.append(line.rstrip())
        flush()
    return "\n".join(blocks)


def source_digest(stream):
    digest = sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
    stream.seek(0)
    return digest.hexdigest()


def cached_source_digest(path):
    stat = path.stat()
    return _source_digest(path, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


@lru_cache(maxsize=4096)
def _source_digest(path, inode, size, modified, changed):
    with path.open("rb") as stream:
        return source_digest(stream)


def html_path(data, digest, label):
    return data / ".problem-html" / digest / f"problem-{label}.html"


def valid_italic(node):
    return node.tag == "i" and not node.attrib and not len(node) and bool((node.text or "").strip())


def valid_list(node, depth=0):
    if depth >= 32 or node.attrib or (node.text or "").strip() or not len(node):
        return False
    return all(
        item.tag == "li" and not item.attrib and not (item.tail or "").strip()
        and ((item.text or "").strip() or len(item))
        and all(
            valid_italic(child)
            or (child.tag == "p" and not child.attrib and (child.text or len(child))
                and all(valid_italic(part) for part in child))
            or (child.tag in LIST_TAGS and valid_list(child, depth + 1))
            for child in item
        )
        for item in node
    )


def validate_html(html):
    """Allow text blocks, lists, and numbered statement markers."""
    try:
        root = ElementTree.fromstring("<article>" + html + "</article>")
    except (ValueError, ElementTree.ParseError):
        return None
    if (root.text or "").strip():
        return None
    for node in root:
        if node.attrib or (node.tail or "").strip():
            return None
        if node.tag in LIST_TAGS:
            if not valid_list(node):
                return None
        elif node.tag in {"p", "h3"}:
            if not all(valid_italic(child) for child in node):
                return None
        elif len(node) or (
            not FIGURE_NUMBER.fullmatch(node.text or "") if node.tag in {"figure", "sample"} else node.tag not in BLOCK_TAGS
        ):
            return None
        node.tail = None
    return Markup("\n".join(ElementTree.tostring(node, encoding="unicode") for node in root if node.text or len(node)))


def split_sample_html(html):
    """Move recognizable sample blocks from older HTML into input/output pairs."""
    if not html:
        return html, []
    try:
        blocks = list(ElementTree.fromstring("<article>" + str(html) + "</article>"))
    except ElementTree.ParseError:
        return html, []
    body, samples, numbered = [], [], {}
    position = 0
    while position < len(blocks):
        block = blocks[position]
        heading = SAMPLE_HEADING.fullmatch((block.text or "").strip().rstrip(":")) if block.tag == "h3" else None
        position += 1
        if not heading or position == len(blocks) or blocks[position].tag != "pre":
            body.append(block)
            continue
        first_kind, first_number, second_kind, second_number = heading.groups()
        kind = (first_kind or second_kind).lower()
        number = first_number or second_number
        text = []
        while position < len(blocks) and blocks[position].tag == "pre":
            text.append(blocks[position].text or "")
            position += 1
        if number:
            pair = numbered.get(number)
        else:
            pair = next((item for item in samples if item[kind] is None), None)
        if pair is None or pair[kind] is not None:
            pair = dict(input=None, output=None)
            samples.append(pair)
            if number:
                numbered[number] = pair
        pair[kind] = "\n".join(text)
    if not samples:
        return html, samples
    return Markup("".join(ElementTree.tostring(block, encoding="unicode") for block in body).strip()), samples


def read_html(path):
    try:
        return validate_html(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save_html(path, html, *, replace_existing=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(html)
        if replace_existing:
            temporary.replace(path)
        else:
            path.hardlink_to(temporary)
    finally:
        temporary.unlink(missing_ok=True)


def problem_html(data, digest, label, start, end, load_pdf):
    path = html_path(data, digest, label)
    cached = read_html(path)
    if cached is not None:
        return cached
    html = transcribe(load_pdf(), start, end, label)
    try:
        save_html(path, html, replace_existing=False)
    except FileExistsError:
        cached = read_html(path)
        if cached is not None:
            return cached
    except OSError:
        # The statement is still readable on deployments with a read-only data directory.
        pass
    return Markup(html)
