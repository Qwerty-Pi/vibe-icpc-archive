"""Find problem page ranges and extract them from archived statements."""
import re
from collections import Counter
from functools import lru_cache
from io import BytesIO

from pypdf import PdfReader, PdfWriter

HEADING = re.compile(r"^Problem\s+([A-Z])(?:\s*[:.\-–]\s*(.*))?$", re.IGNORECASE)
SHORT_HEADING = re.compile(r"^([A-Z])[.):]\s+(.+)$")
LIMIT_LINE = re.compile(r"^(?:time|memory) limit\b|^Input\b|^Output\b", re.IGNORECASE)


def heading(text):
    match = HEADING.fullmatch(text) or SHORT_HEADING.fullmatch(text)
    if match:
        label, title = match.groups()
        return label.upper(), title


def bookmarks(pdf, outline):
    for item in outline:
        if isinstance(item, list):
            yield from bookmarks(pdf, item)
        elif match := heading(item.title.strip()):
            page = pdf.get_destination_page_number(item)
            if page is not None and page >= 0:
                yield page, *match


def page_heading(page):
    lines = [" ".join(line.split()) for line in (page.extract_text() or "").splitlines() if line.strip()][:8]
    first = next(((index, match) for index, line in enumerate(lines) if (match := heading(line))), None)
    if first is None:
        return None
    index, (label, title) = first
    if index + 1 < len(lines):
        candidate = lines[index + 1]
        prefix = label + " "
        if title and candidate.startswith(prefix) and title.startswith(candidate[len(prefix):]):
            title = candidate[len(prefix):]
        elif not title and len(candidate) <= 100 and not LIMIT_LINE.match(candidate) and not heading(candidate):
            title = candidate
    return label, title


def problem_index(path):
    try:
        stat = path.stat()
        return read_index(path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    except OSError:
        return ()


@lru_cache(maxsize=512)
def read_index(path, size, modified, changed):
    problems = {}
    try:
        with path.open("rb") as stream:
            pdf = PdfReader(stream)
            page_count = len(pdf.pages)
            try:
                for page, label, title in bookmarks(pdf, pdf.outline):
                    if page < page_count:
                        problems.setdefault(label, (page, title))
            except Exception:
                pass
            for number, page in enumerate(pdf.pages):
                try:
                    match = page_heading(page)
                except Exception:
                    continue
                if not match:
                    continue
                label, title = match
                previous_page, previous_title = problems.setdefault(label, (number, title))
                if previous_page == number and not previous_title:
                    problems[label] = number, title
    except Exception:
        return ()
    ordered = sorted(problems.items(), key=lambda item: item[1][0])
    starts = [page for _, (page, _) in ordered]
    counts = Counter(starts)
    return tuple(
        (label, title, start, end)
        for (label, (start, title)), end in zip(ordered, starts[1:] + [page_count])
        if counts[start] == 1
    )


def extract_problem(pdf, start, end):
    """Write a standalone PDF for a zero-based, half-open page range."""
    if not 0 <= start < end <= len(pdf.pages):
        raise ValueError("Problem page range is outside the PDF.")
    writer = PdfWriter()
    writer.append(pdf, pages=(start, end), import_outline=False)
    statement = BytesIO()
    writer.write(statement)
    statement.seek(0)
    return statement
