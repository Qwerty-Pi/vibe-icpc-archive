"""A filesystem-backed ICPC contest archive."""
import json
import os
import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import date, timedelta
from hashlib import sha256
from hmac import compare_digest
from io import BytesIO
from pathlib import Path
from secrets import token_urlsafe
from shlex import quote
from time import monotonic
from uuid import uuid4

from flask import Flask, Response, abort, flash, g, jsonify, redirect, render_template, request, send_file, session, url_for
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from problem_figures import FIGURE_MARKER, crop_figure_svg, embed_figures, validate_figures
from problem_html import SAMPLE_MARKER, cached_source_digest, html_path, problem_html, read_html, save_html, source_digest, split_sample_html, validate_html
from problem_index import extract_problem, problem_index
from werkzeug.security import check_password_hash

from discovery import (
    CATALOG_FILE, CATALOG_SOURCE, MIRROR_PROGRESS_FILE, OPEN_ALIASES, PRIVATE_PROGRESS_FILE, STATEMENT_DIRECTORIES,
    TUTORIAL_DIRECTORIES, PROGRESS_FILE, catalog_entries, coverage_rows, coverage_summary,
    area_label, level_key, official_title_evidence, read_json, saved_files, statement_pdf_ids, tutorial_pdf_ids,
)

from constants import (
    REGIONS, LEVELS
)

ROOT = Path(__file__).resolve().parent
ID_PATTERN = re.compile(r"[a-z0-9]+(?:[-_][a-z0-9]+)*")
YEAR_PATTERN = re.compile(r"\b(?:19|20)\d{2}\b")
FILE_LIMIT = 25 * 1024 * 1024
BATCH_LIMIT = 30
AGENT_ENDPOINTS = {"agent_jobs", "problem_pdf", "problem_figure", "update_problem_statement",
                   "update_problem_classification"}
CLASSIFICATION_SCAN_SECONDS = 4
CLASSIFICATION_DIFFICULTIES = {"easy", "medium", "hard"}
DEFAULT_CLASSIFICATION_PROMPT = (
    "Read the finished statement_html in the job. Identify the main algorithms or concepts needed for an efficient "
    "solution, using the constraints and input/output requirements to judge its difficulty.\n\n"
    "Submit a short list of tags such as graphs, dynamic programming, or interactive. Estimate difficulty on "
    "the scale easy (straightforward implementation or standard technique), medium (a significant insight "
    "or combination of techniques), or hard (advanced techniques or several non-obvious insights)."
)
CLASSIFICATION_INSTRUCTIONS = (
    "PATCH update_url with tags (an array of strings), difficulty, source_sha256, and statement_sha256. "
    "Copy both hashes from the job. The difficulty field accepts easy, medium, or hard.",
    "If jobs is empty and next_cursor is present, request the same queue with after set to next_cursor. "
    "An empty jobs array with a null next_cursor means the scan is complete."
)
STATEMENT_HEADER_FIELDS = ("problem_name", "input_limit", "output_limit", "time_limit", "memory_limit")
STATEMENT_HEADER_INSTRUCTIONS = (
    "Read the header of the problem PDF and submit problem_name, input_limit, output_limit, time_limit, "
    "and memory_limit as separate top-level JSON fields. Use strings preserving the printed values and units, "
    "or null for missing values. For input_limit and output_limit, copy the input/output header value "
    "as printed, such as standard input, standard output, or a filename. "
    r"Use \(…\) for math in problem_name. "
    "Keep the header lines out of statement_html and retain the body’s Input and Output sections."
)
STATEMENT_SAMPLE_INSTRUCTIONS = (
    'Put sample I/O in a top-level samples JSON array, ordered as in the PDF. '
    'Each item is an object with input and output strings, for example {"input":"4\\n","output":"5\\n"}. '
    'Preserve line breaks and spaces. Use null for a missing side, an empty string for a printed empty block, '
    'and [] when the PDF has no samples. Keep sample I/O blocks and their headings out of statement_html. '
    'In statement_html, place <sample>1</sample>, <sample>2</sample>, and so on at the original position '
    'of each sample block. Use every sample number exactly once and in order. Immediately after each marker, '
    'keep that sample’s explanation, if the PDF provides one, including its heading and figures. '
    'For interactive samples, interleave judge and contestant messages in chronological order. '
    'Read/Input is the judge-to-contestant column. Write/Output is the contestant-to-judge column. '
    'Put each transcript line on its own row, with text only on the side that speaks on that row. '
    'Build input and output as parallel lists of lines, placing an empty string on the silent side, '
    'then join each list with newline characters. Preserve all leading, interior, and trailing empty rows. '
    'For a contestant query, judge reply, and another contestant query, submit '
    r'{"input":"\n12\n","output":"1 1 1\n\n1 1 1"}. '
    'Preserve the printed spacing of ordinary, non-interactive samples.'
)
STATEMENT_FIGURE_INSTRUCTIONS = (
    'Embed every diagram or image in its original position in statement_html. '
    'Send an ordered figures array of objects with page, bbox, alt, and optional caption. '
    'page is one-based in the problem-only PDF. bbox is [left, top, right, bottom] with values from 0 to 1 '
    'relative to the displayed page, measured from the top-left. Divide pixel coordinates by the rendered '
    'page width or height to get these fractions. Include the full figure in its bounding box and put '
    'its printed caption in caption. Insert <figure>1</figure> at the position of the first figure, '
    '<figure>2</figure> for the second, and so on. The archive replaces the markers with lossless SVG '
    'crops from the PDF. Use figures: [] if there are no figures.'
)
STATEMENT_LIST_INSTRUCTIONS = (
    "Use <ul> for bullet lists and <ol> for numbered lists, with one <li> per item. "
    "If the PDF introduces a list with prose, put that prose in a <p> and place the complete list "
    "immediately after </p>. Keep the entire list together. "
    "For example: <p>The input consists of:</p><ul><li>One integer.</li><li>One string.</li></ul>. "
    "Put a sublist inside its parent <li>. Keep any follow-up paragraph that belongs to that item "
    "inside the same <li> after the sublist. Omit typed bullets and item numbers and use no attributes."
)
STATEMENT_TYPOGRAPHY_INSTRUCTIONS = (
    r"Preserve italic prose with <i>…</i>, for example <i>judge program</i>. "
    r"Use \(…\) or \[…\] for math, including italic math variables such as \(n\). Do not wrap math in <i>. "
    r"Preserve code font with \(\texttt{…}\), including literal letters and digits in a range, "
    r"for example \(\texttt{a}\)–\(\texttt{z}\). Code font takes precedence over italics and numeric math styling."
)
DEFAULT_STATEMENT_PROMPT = (
    "Preserve the statement, constraints, input, output, examples, and notes in order. "
    "Transcribe the content without solving the problem or inventing omitted details. "
    "\n\n"
    r"Use <h3> for section headings, <p> for prose, and <pre> for preformatted text in the statement body. "
    r"Use \(…\) for inline math and \[…\] for display math. "
    "Escape HTML special characters in text and use elements without attributes."
)


class Invalid(ValueError):
    pass


def slug(value):
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:75].rstrip("-") or "contest"


def next_id(value, existing):
    candidate, number = value, 2
    while candidate in existing:
        candidate = f"{value}-{number}"
        number += 1
    return candidate


def title_candidate(value):
    value = " ".join(str(value or "").split())
    if not 5 <= len(value) <= 140:
        return ""
    if re.fullmatch(r"(?:the )?(?:icpc|acm-icpc|problem\s*(?:set|booklet|statements?)|contest|cover|untitled|document)(?:[ ._-]*\d+)?", value, re.I):
        return ""
    if re.search(r"\.pdf$|^Microsoft Word|^page \d+|^problem\s+[A-Z][.: ]", value, re.I):
        return ""
    return value


def inspect_pdf(stream, filename):
    if not re.search(r"\.pdf$", filename, re.I):
        raise Invalid("Choose a PDF file.")
    if b"%PDF-" not in stream.read(1024):
        raise Invalid("This file is not a PDF.")
    stream.seek(0)
    try:
        pdf = PdfReader(stream)
        if pdf.is_encrypted:
            raise Invalid("Remove the PDF password before importing.")
        pages = len(pdf.pages)
        if not pages:
            raise Invalid("The PDF has no pages.")
    except Invalid:
        raise
    except Exception as exc:
        raise Invalid("This PDF could not be opened.") from exc

    metadata, cover = "", ""
    try:
        metadata = title_candidate(pdf.metadata.title if pdf.metadata else "")
    except Exception:
        pass
    try:
        cover = (pdf.pages[0].extract_text() or "")[:4000]
    except Exception:
        pass

    filename_title = re.sub(r"[_\-]+", " ", Path(filename).stem).strip()
    filename_title = filename_title.title() if filename_title.islower() else filename_title
    filename_title = re.sub(r"\bicpc\b", "ICPC", filename_title, flags=re.I)
    lines = [title_candidate(line) for line in cover.splitlines()[:12]]
    contest_words = r"icpc|world finals|regional|programming (?:contest|competition)|practice contest|qualifier"
    heading = next((line for line in lines if re.search(contest_words, line, re.I)), "")
    informative_metadata = re.search(contest_words, metadata, re.I)
    informative_filename = re.search(contest_words, filename_title, re.I)
    if informative_metadata:
        title, source = metadata, "PDF metadata"
    elif heading:
        title, source = heading, "first page"
    elif informative_filename or not metadata:
        title, source = filename_title or "Untitled contest", "filename"
    else:
        title, source = metadata, "PDF metadata"

    year = YEAR_PATTERN.search(f"{title} {filename_title} {cover[:600]}")
    cover_heading = " ".join(line for line in lines[:8] if line)
    level_evidence = f"{title} {cover_heading}"
    if re.search(r"\b(?:practice contest|practice problem set|training contest|warm[- ]?up contest)\b",
                 title, re.I):
        region = "practice"
    elif re.search(r"\bworld (?:finals|championship)\b", level_evidence, re.I):
        region = "world-finals"
    elif re.search(r"\b(?:regional finals|championship)\b", level_evidence, re.I):
        region = "regional-finals"
    elif re.search(r"\b(?:subregional|preliminar(?:y|ies)|qualifier)\b", level_evidence, re.I):
        region = "subregional"
    elif re.search(r"\bregional(?: contest| programming contest)?\b", level_evidence, re.I):
        region = "regional"
    else:
        region = "practice"
    return {"title": title[:140], "id": slug(title), "year": year[0] if year else "",
            "region": region, "pages": pages, "source": source}


def validate(fields):
    if not isinstance(fields, dict):
        raise Invalid("Provide contest details.")
    contest_id = str(fields.get("id") or "").strip().lower()
    title = str(fields.get("title") or "").strip()
    year = str(fields.get("year") or "").strip()
    region = level_key(fields.get("region"))
    if len(contest_id) > 80 or not ID_PATTERN.fullmatch(contest_id):
        raise Invalid("Use up to 80 lowercase letters, numbers, hyphens or underscores for the ID.")
    if not title or len(title) > 140:
        raise Invalid("Enter a title of up to 140 characters.")
    if year and not YEAR_PATTERN.fullmatch(year):
        raise Invalid("Enter a four-digit year between 1900 and 2099.")
    contest_date = str(fields.get("date") or "").strip()
    if contest_date:
        try:
            if date.fromisoformat(contest_date).isoformat() != contest_date:
                raise ValueError
        except ValueError as error:
            raise Invalid("Enter a valid contest date in YYYY-MM-DD format.") from error
    return contest_id, title, int(year) if year else None, region, contest_date or None


def create_app(data_dir=None):
    app = Flask(__name__)
    data = Path(data_dir or os.environ.get("ICPC_DATA_DIR") or ROOT / "data").resolve()
    data.mkdir(parents=True, exist_ok=True)
    manifest = json.loads((ROOT / "data" / "open-contests.json").read_text(encoding="utf-8"))
    problem_titles = read_json(ROOT / "data", "problem-title-sources.json", {})
    open_contests = {f"open/{entry['id']}.pdf": entry for entry in manifest}
    uploads = data / ".uploads"
    uploads.mkdir(exist_ok=True)
    app.config.update(
        MAX_CONTENT_LENGTH=100 * 1024 * 1024,
        MAX_FORM_PARTS=100,
        SECRET_KEY=os.environ.get("ICPC_SECRET_KEY"),
        ADMIN_USERNAME=os.environ.get("ICPC_ADMIN_USERNAME", "archive"),
        ADMIN_PASSWORD_HASH=os.environ.get("ICPC_ADMIN_PASSWORD_HASH"),
        AGENT_TOKEN=os.environ.get("ICPC_AGENT_TOKEN"),
        SESSION_COOKIE_NAME="icpc_session",
        SESSION_COOKIE_PATH="/",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("ICPC_SECURE_COOKIES") == "1",
        SESSION_REFRESH_EACH_REQUEST=False,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
    )
    if not app.config["ADMIN_PASSWORD_HASH"] and not app.secret_key:
        app.secret_key = token_urlsafe(32)

    @contextmanager
    def database(write=False):
        connection = sqlite3.connect(data / ".archive.sqlite3")
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                if write:
                    connection.execute("BEGIN IMMEDIATE")
                yield connection
        finally:
            connection.close()

    with database(write=True) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS contests (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, year INTEGER, region TEXT NOT NULL,
            path TEXT NOT NULL UNIQUE, filename TEXT NOT NULL, pages INTEGER NOT NULL,
            sample INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        db.execute("CREATE TABLE IF NOT EXISTS imported (path TEXT PRIMARY KEY)")
        db.execute("""CREATE TABLE IF NOT EXISTS agent_credentials (
            id INTEGER PRIMARY KEY CHECK (id = 1), token TEXT NOT NULL
        )""")
        existing_gallery = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'agent_prompts'"
        ).fetchone()
        db.execute("""CREATE TABLE IF NOT EXISTS agent_prompts (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, purpose TEXT NOT NULL,
            body TEXT NOT NULL, is_transcription_default INTEGER NOT NULL DEFAULT 0
                CHECK (is_transcription_default IN (0, 1))
        )""")
        db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS agent_prompts_transcription_default
            ON agent_prompts(is_transcription_default) WHERE is_transcription_default = 1""")
        if not existing_gallery:
            legacy_table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'agent_prompt'"
            ).fetchone()
            legacy = db.execute("SELECT formatting FROM agent_prompt WHERE id = 1").fetchone() if legacy_table else None
            db.execute("""INSERT INTO agent_prompts (name, purpose, body, is_transcription_default)
                VALUES (?, ?, ?, 1)""", ("Statement formatting", "ICPC statement transcription",
                                         legacy["formatting"] if legacy else DEFAULT_STATEMENT_PROMPT))
        if "is_classification_default" not in {row["name"] for row in db.execute("PRAGMA table_info(agent_prompts)")}:
            db.execute("""ALTER TABLE agent_prompts ADD COLUMN is_classification_default INTEGER NOT NULL
                DEFAULT 0 CHECK (is_classification_default IN (0, 1))""")
            db.execute("""INSERT INTO agent_prompts (name, purpose, body, is_classification_default)
                VALUES (?, ?, ?, 1)""", ("Tags and difficulty", "ICPC problem classification", DEFAULT_CLASSIFICATION_PROMPT))
        db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS agent_prompts_classification_default
            ON agent_prompts(is_classification_default) WHERE is_classification_default = 1""")
        db.execute("""CREATE TABLE IF NOT EXISTS finished_statements (
            contest_id TEXT NOT NULL, digest TEXT NOT NULL, label TEXT NOT NULL,
            PRIMARY KEY (contest_id, digest, label)
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS statement_headers (
            contest_id TEXT NOT NULL, digest TEXT NOT NULL, label TEXT NOT NULL, fields TEXT NOT NULL,
            PRIMARY KEY (contest_id, digest, label)
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS problem_classifications (
            contest_id TEXT NOT NULL, digest TEXT NOT NULL, label TEXT NOT NULL,
            statement_sha256 TEXT NOT NULL, tags TEXT NOT NULL, difficulty TEXT NOT NULL,
            PRIMARY KEY (contest_id, digest, label)
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS contest_metadata (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, year INTEGER, region TEXT NOT NULL,
            area TEXT, prefer_upload INTEGER NOT NULL DEFAULT 0
        )""")
        for table in ("contests", "contest_metadata"):
            if "date" not in {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}:
                db.execute(f"ALTER TABLE {table} ADD COLUMN date TEXT")
        db.execute("""CREATE TABLE IF NOT EXISTS contest_renames (
            source_id TEXT PRIMARY KEY, current_id TEXT NOT NULL UNIQUE
        )""")
        db.execute("CREATE TABLE IF NOT EXISTS deleted_contests (id TEXT PRIMARY KEY)")
        for row in db.execute("SELECT DISTINCT region FROM contests").fetchall():
            key = level_key(row["region"])
            if key != row["region"]:
                db.execute("UPDATE contests SET region = ? WHERE region = ?", (key, row["region"]))

    def licensed_source(relative):
        if relative in open_contests:
            return open_contests[relative]
        path = Path(relative)
        if path.parent in {Path("open"), Path("mirrors"), Path("statement")}:
            return read_json(data, path.with_suffix(".json"), None)
        return None

    tutorial_folders = tuple(data / directory for directory in TUTORIAL_DIRECTORIES)

    def is_tutorial_path(path):
        return any(path.is_relative_to(folder) for folder in tutorial_folders)

    def sync_directory():
        candidates = []
        for folder, directories, files in os.walk(data):
            if is_tutorial_path(Path(folder)):
                directories.clear()
                continue
            directories[:] = [name for name in directories if not name.startswith(".")]
            for name in files:
                path = Path(folder) / name
                if not name.startswith(".") and path.suffix.lower() == ".pdf" and path.is_file() and path.resolve() == path:
                    candidates.append((path.relative_to(data).as_posix(), path))
        with database() as db:
            known = {row[0] for row in db.execute("SELECT path FROM imported")}
        pending = []
        named_statements = {r["id"] for r in read_json(data, CATALOG_FILE, {})["contests"]}
        named_statements.update(alias for key, alias in OPEN_ALIASES.items() if key in named_statements)
        with database() as db:
            named_statements.update(display for key, display in contest_renames(db).items() if key in named_statements)
        for relative, path in sorted(candidates):
            if relative in known or (path.parent == data / "statement" and path.stem in named_statements):
                continue
            try:
                with path.open("rb") as stream:
                    inferred = inspect_pdf(stream, path.name)
                source = licensed_source(relative)
                if source:
                    inferred.update({key: source[key] for key in ("title", "id", "year", "region")})
                if path.parent == data / "statement":
                    if re.fullmatch(r"(?:bapc(?:-prelims)?|benelux)-\d{4}", path.stem):
                        inferred["id"] = path.stem.replace("benelux-", "bapc-", 1)
            except (Invalid, OSError) as exc:
                app.logger.warning("Skipping %s: %s", relative, exc)
                continue
            pending.append((relative, path, inferred))
        if not pending:
            return
        with database(write=True) as db:
            existing = {row[0] for row in db.execute("SELECT id FROM contests UNION SELECT current_id FROM contest_renames")}
            deleted = deleted_contest_ids(db)
            existing.update(deleted)
            for relative, path, inferred in pending:
                if not db.execute("INSERT OR IGNORE INTO imported VALUES (?)", (relative,)).rowcount:
                    continue
                if inferred["id"] in deleted or path.stem in deleted:
                    continue
                if (relative.startswith("mirrors/") or (
                    relative.startswith("statement/") and re.fullmatch(r"bapc(?:-prelims)?-\d{4}", inferred["id"])
                )) and inferred["id"] in existing:
                    continue
                contest_id = next_id(inferred["id"], existing)
                existing.add(contest_id)
                db.execute("""INSERT INTO contests
                    (id, title, year, region, path, filename, pages, sample)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (contest_id, inferred["title"], int(inferred["year"]) if inferred["year"] else None,
                     level_key(inferred["region"]), relative, path.name, inferred["pages"],
                     int(relative.startswith("examples/"))))

    def source_contest_id(db, contest_id):
        row = db.execute("SELECT source_id FROM contest_renames WHERE current_id = ?", (contest_id,)).fetchone()
        return row["source_id"] if row else contest_id

    def contest_renames(db):
        return dict(db.execute("SELECT source_id, current_id FROM contest_renames"))

    def deleted_contest_ids(db):
        return {row[0] for row in db.execute("SELECT id FROM deleted_contests")}

    def contest_deleted(db, contest_id):
        return db.execute("SELECT 1 FROM deleted_contests WHERE id = ?", (contest_id,)).fetchone() is not None

    def get_contest(db, contest_id):
        row = db.execute("SELECT * FROM contests WHERE id = ?", (source_contest_id(db, contest_id),)).fetchone()
        if row is None:
            abort(404)
        return row

    def public(row):
        result = {key: row[key] for key in row.keys() if key != "path"}
        source = licensed_source(row["path"])
        if source:
            result["date"] = result.get("date") or source.get("date")
            result["attribution"] = {key: source[key] for key in ("credit", "url", "license", "license_url", "evidence_url")
                                     if key in source}
        return result

    def read_upload(upload):
        content = upload.stream.read(FILE_LIMIT + 1)
        if len(content) > FILE_LIMIT:
            raise Invalid("Each PDF must be 25 MB or smaller.")
        filename = upload.filename.replace("\\", "/").rsplit("/", 1)[-1]
        return content, filename, inspect_pdf(BytesIO(content), filename)

    def remove_managed(path):
        if path.startswith(".uploads/"):
            try:
                (data / path).unlink(missing_ok=True)
            except OSError:
                app.logger.exception("Could not remove managed PDF %s", path)

    def store_upload(content, paths, contest_id=None):
        path = f".uploads/{contest_id or uuid4().hex}.pdf"
        try:
            with (data / path).open("xb") as stream:
                paths.append(path)
                stream.write(content)
        except FileExistsError as error:
            raise Invalid("A statement file with that ID already exists.") from error
        return path

    def admin_signed_in():
        return not app.config["ADMIN_PASSWORD_HASH"] or session.get("admin") == app.config["ADMIN_USERNAME"]

    def valid_csrf(token):
        expected = session.get("csrf")
        return bool(expected and token and token.isascii() and compare_digest(expected, token))

    def agent_token(create=False):
        configured = app.config["AGENT_TOKEN"]
        if configured:
            return configured
        with database() as db:
            row = db.execute("SELECT token FROM agent_credentials WHERE id = 1").fetchone()
        if row:
            return row["token"]
        if create:
            with database(write=True) as db:
                db.execute("INSERT OR IGNORE INTO agent_credentials VALUES (1, ?)", (token_urlsafe(32),))
                return db.execute("SELECT token FROM agent_credentials WHERE id = 1").fetchone()["token"]
        return None

    def agent_json_requested():
        return (request.args.get("format") == "json"
                or request.accept_mimetypes.best_match(["text/html", "application/json"]) == "application/json")

    @app.before_request
    def protect_admin():
        if request.endpoint in {"admin_login", "static"}:
            return
        supplied = request.headers.get("X-Archive-Agent-Token", "")
        if request.endpoint in AGENT_ENDPOINTS and supplied and supplied.isascii():
            token = agent_token()
            if token and token.isascii() and compare_digest(supplied, token):
                g.agent_token_authenticated = True
                return
        is_api = request.path.startswith("/admin/api/")
        if not admin_signed_in():
            if (is_api or request.path.startswith("/api/")
                    or (request.endpoint == "agent_jobs" and agent_json_requested())):
                return jsonify(error="Sign in to access the archive."), 401
            if request.endpoint in {"contest_page", "problem_page", "contest_problems_page"}:
                return redirect(url_for("admin_login", contest=request.view_args["contest_id"],
                                        problem=request.view_args.get("label"),
                                        next="contest_problems_page" if request.endpoint == "contest_problems_page" else None),
                                code=303)
            destination = request.endpoint if request.endpoint in {"coverage", "home", "agent_jobs", "edit_agent_prompt"} else None
            return redirect(url_for("admin_login", next=destination), code=303)
        if is_api and request.method in {"POST", "PATCH", "DELETE"}:
            if request.headers.get("X-Archive-Request") != "1":
                return jsonify(error="Missing archive request header."), 403
            if not valid_csrf(request.headers.get("X-Archive-CSRF")):
                return jsonify(error="The admin session changed. Reload the page and try again."), 403

    @app.after_request
    def prevent_admin_caching(response):
        if request.endpoint != "static":
            response.cache_control.no_store = True
        return response

    @app.route("/admin/login", methods=["GET", "POST"])
    def admin_login():
        password_hash = app.config["ADMIN_PASSWORD_HASH"]
        if password_hash and not app.secret_key:
            return render_template("login.html", error="Administrator sign-in has not been configured."), 503
        destination = request.args.get("next")
        all_problems = destination == "contest_problems_page"
        if destination not in {"home", "coverage", "agent_jobs", "edit_agent_prompt"}:
            destination = "admin"
        contest_id = request.args.get("contest", "")
        contest_id = contest_id if ID_PATTERN.fullmatch(contest_id) else None
        label = request.args.get("problem", "")
        label = label if re.fullmatch(r"[A-Z]", label) else None
        destination_url = url_for(destination)
        if contest_id:
            if all_problems:
                destination_url = url_for("contest_problems_page", contest_id=contest_id)
            elif label:
                destination_url = url_for("problem_page", contest_id=contest_id, label=label)
            else:
                destination_url = url_for("contest_page", contest_id=contest_id)
        if admin_signed_in():
            return redirect(destination_url, code=303)
        next_page = "contest_problems_page" if all_problems and contest_id else destination
        login_url = url_for("admin_login", next=next_page if next_page != "admin" else None,
                            contest=contest_id, problem=label if contest_id else None)
        if request.method == "POST":
            request.max_content_length = 8192
            if not valid_csrf(request.form.get("csrf")):
                return render_template("login.html", token=session.setdefault("csrf", token_urlsafe(32)),
                                       action=login_url, error="The form expired. Please try again."), 400
            username = request.form.get("username", "")
            password = request.form.get("password", "")
            password_matches = len(password) <= 1024 and check_password_hash(password_hash, password)
            if username == app.config["ADMIN_USERNAME"] and password_matches:
                session.clear()
                session.permanent = True
                session["admin"] = username
                session["csrf"] = token_urlsafe(32)
                return redirect(destination_url, code=303)
            return render_template("login.html", token=session["csrf"], action=login_url,
                                   error="The username or password is incorrect."), 401
        return render_template("login.html", token=session.setdefault("csrf", token_urlsafe(32)), action=login_url)

    @app.post("/admin/logout")
    def admin_logout():
        if not valid_csrf(request.form.get("csrf")):
            abort(403)
        session.clear()
        return redirect(url_for("admin_login"), code=303)

    @app.errorhandler(Invalid)
    def invalid(exc):
        return jsonify(error=str(exc)), 400

    @app.errorhandler(404)
    def missing(_):
        return jsonify(error="This contest or PDF could not be found."), 404

    @app.errorhandler(413)
    def too_large(_):
        return jsonify(error="Keep each request under 100 MB and each PDF under 25 MB."), 413

    @app.get("/")
    def home():
        return render_template(
            "index.html",
            is_admin=False,
            regions=REGIONS,
            levels=LEVELS,
        )

    @app.get("/admin/")
    def admin():
        return render_template(
            "index.html",
            is_admin=True,
            csrf_token=session.setdefault("csrf", token_urlsafe(32)), # edit token
            regions=REGIONS,
            levels=LEVELS,
        )

    @app.get("/admin/coverage")
    def coverage():
        return render_template("coverage.html", source=CATALOG_SOURCE)

    @app.get("/styling")
    def styling():
        return render_template("styling.html")
    
    @app.get("/admin/api/coverage/progress")
    def coverage_progress():
        scan = read_json(data, PROGRESS_FILE, {"state": "Not started", "events": []})
        scan["mirror"] = read_json(data, MIRROR_PROGRESS_FILE, {"state": "Not started", "events": []})
        scan["private_backup"] = read_json(data, PRIVATE_PROGRESS_FILE, {"state": "Not started", "events": []})
        return jsonify(scan)

    @app.get("/admin/statements/<contest_id>")
    def statement_pdf(contest_id):
        if not ID_PATTERN.fullmatch(contest_id):
            abort(404)
        with database() as db:
            if contest_deleted(db, contest_id):
                abort(404)
        path = next(saved_files(data, STATEMENT_DIRECTORIES, f"{contest_id}.pdf"), None)
        if path is None:
            abort(404)
        return send_file(path, mimetype="application/pdf", download_name=f"{contest_id}.pdf",
                         as_attachment=request.path.startswith("/admin/private-pdfs/") or request.args.get("download") == "1",
                         max_age=0)

    @app.get("/admin/tutorials/<contest_id>")
    def tutorial_pdf(contest_id):
        if not ID_PATTERN.fullmatch(contest_id):
            abort(404)
        with database() as db:
            if contest_deleted(db, contest_id):
                abort(404)
        path = next(saved_files(data, TUTORIAL_DIRECTORIES, f"{contest_id}.pdf"), None)
        if path is None:
            abort(404)
        return send_file(path, mimetype="application/pdf", download_name=f"{contest_id}-tutorial.pdf",
                         as_attachment=True, max_age=0)

    def metadata_overrides(db):
        return {row["id"]: dict(row) for row in db.execute("SELECT * FROM contest_metadata")}

    def apply_metadata(entry, overrides):
        if override := overrides.get(entry["id"]) or overrides.get(entry.get("local_id")):
            entry.update({field: override[field] for field in ("title", "year", "region", "area")})
            if override["date"] is not None:
                entry["date"] = override["date"]

    def saved_document_id(current_id, source_id, aliases, available):
        return next((key for key in (current_id, source_id, *aliases) if key in available), None)

    @app.get("/admin/api/coverage")
    def coverage_data():
        sync_directory()
        catalog = read_json(data, CATALOG_FILE, {"contests": [], "series": []})
        with database() as db:
            local = [dict(row) for row in db.execute("SELECT * FROM contests")
                     if (data / row["path"]).is_file() and not is_tutorial_path(data / row["path"])]
            overrides = metadata_overrides(db)
            renames = contest_renames(db)
            deleted = deleted_contest_ids(db)
        hidden_ids = {alias for row in catalog["contests"] for alias in row.get("document_aliases", ())}
        editions = [row for row in catalog["contests"] if row["id"] not in deleted]
        rows = coverage_rows(editions, [row for row in local if row["id"] not in hidden_ids | deleted])
        saved = statement_pdf_ids(data) - deleted
        tutorials = tutorial_pdf_ids(data) - deleted
        for row in rows:
            apply_metadata(row, overrides)
            source_id = row["id"]
            row["id"] = renames.get(source_id, renames.get(row.get("local_id"), source_id))
            aliases = (*row.get("document_aliases", ()), OPEN_ALIASES.get(source_id))
            if key := saved_document_id(row["id"], source_id, aliases, saved):
                row.update(private_copy=True, statement_id=key)
            if key := saved_document_id(row["id"], source_id, aliases, tutorials):
                row.update(tutorial_pdf=True, tutorial_id=key)
            if row.get("local_id") or row.get("private_copy"):
                local_id = row.get("local_id")
                problem_contest_id = renames.get(local_id, local_id) if local_id else row["id"]
                row["html_coverage_url"] = url_for("statement_coverage", contest_id=problem_contest_id)
        rows.sort(key=lambda row: (-(row["year"] or 0), row["title"].casefold(), row["id"]))
        years = sorted({row["year"] for row in rows if row["year"]}, reverse=True)
        for row in rows:
            if not row.get("area") and row["region"] == "world-finals":
                row["area"] = "International"
        areas = sorted({row.get("area") or "Unassigned" for row in rows})
        return jsonify(rows=rows, years=years, areas=areas, tiers=list(REGIONS), level_labels=LEVELS, series=catalog["series"],
                       summary=coverage_summary(rows), private_count=len(saved), tutorial_count=len(tutorials))

    @app.get("/admin/api/coverage/contests/<contest_id>/statements")
    def statement_coverage(contest_id):
        entry, _, path = contest_documents(contest_id)
        indexed = titled_problems(contest_id, path)
        if not indexed:
            return jsonify(problems=[], finished=0, total=0)
        try:
            digest = statement_digest(path)
        except OSError:
            abort(404)
        with database() as db:
            finished = {row["label"] for row in db.execute(
                "SELECT label FROM finished_statements WHERE contest_id = ? AND digest = ?", (entry["id"], digest)
            )}
        problems = [
            {"label": label, "finished_statement": label in finished,
             "url": url_for("problem_page", contest_id=entry["id"], label=label)}
            for label, _, _, _ in indexed
        ]
        return jsonify(problems=problems, finished=sum(problem["finished_statement"] for problem in problems),
                       total=len(problems))

    def archive_entries(include_all=False):
        sync_directory()
        catalog = read_json(data, CATALOG_FILE, {"contests": []})
        with database() as db:
            local = [public(row) for row in db.execute("SELECT * FROM contests")
                     if (data / row["path"]).is_file() and not is_tutorial_path(data / row["path"])]
            overrides = metadata_overrides(db)
            renames = contest_renames(db)
            deleted = deleted_contest_ids(db)
        local = [row for row in local if row["id"] not in deleted]
        statements = statement_pdf_ids(data) - deleted
        tutorials = tutorial_pdf_ids(data) - deleted
        editions = [row for row in catalog["contests"] if row["id"] not in deleted]
        entries = {row["id"]: row for row in catalog_entries(editions, local)}
        catalog_ids = {row["id"] for row in editions}
        document_aliases = {row["id"]: row.get("document_aliases", ()) for row in editions}
        hidden_ids = {alias for aliases in document_aliases.values() for alias in aliases}
        for key in hidden_ids:
            entries.pop(key, None)
        managed_ids = catalog_ids | {alias for key, alias in OPEN_ALIASES.items() if key in catalog_ids}
        for row in editions:
            contest_id = row["id"]
            display_id = renames.get(contest_id, contest_id)
            aliases = (*document_aliases[contest_id], OPEN_ALIASES.get(contest_id))
            if (include_all or saved_document_id(display_id, contest_id, aliases, statements)
                    or saved_document_id(display_id, contest_id, aliases, tutorials)):
                alias = OPEN_ALIASES.get(contest_id)
                if alias in entries:
                    alias_id = renames.get(alias, display_id)
                    if alias_id in statements or display_id in statements:
                        key = alias_id if alias_id in statements else display_id
                        entries[alias]["statement_url"] = url_for("statement_pdf", contest_id=key)
                        entries[alias]["statement_id"] = key
                    if alias_id in tutorials or display_id in tutorials:
                        key = alias_id if alias_id in tutorials else display_id
                        entries[alias]["tutorial_url"] = url_for("tutorial_pdf", contest_id=key)
                    continue
                if contest_id in entries:
                    continue
                entries[contest_id] = {
                    key: row.get(key) for key in ("id", "title", "year", "region", "area", "source", "pdf_url", "date")
                }
        published = official_title_evidence(data)
        statement_sources = read_json(data, ".statement-research-sources.json", {})
        for contest_id, entry in entries.items():
            display_id = renames.get(contest_id, contest_id)
            if contest_id in published and not entry.get("sample"):
                entry["title"] = published[contest_id]["title"]
            if entry.get("pdf_url"):
                entry["source_pdf_url"] = entry["pdf_url"]
            elif entry.get("attribution"):
                entry["source_pdf_url"] = entry["attribution"]["url"]
            aliases = (*document_aliases.get(contest_id, ()), OPEN_ALIASES.get(contest_id))
            statement_id = saved_document_id(display_id, contest_id, aliases, statements)
            tutorial_id = saved_document_id(display_id, contest_id, aliases, tutorials)
            if statement_id:
                if contest_id in statement_sources:
                    entry["source_pdf_url"] = statement_sources[contest_id]
                entry["statement_url"] = url_for("statement_pdf", contest_id=statement_id)
                entry["statement_id"] = statement_id
            if tutorial_id:
                if not statement_id and not entry.get("filename") and any(
                    saved_files(data, TUTORIAL_DIRECTORIES, f"{tutorial_id}.reclassified")
                ):
                    entry.pop("pdf_url", None)
                entry["tutorial_url"] = url_for("tutorial_pdf", contest_id=tutorial_id)
            if overrides.get(contest_id, {}).get("prefer_upload") and entry.get("filename"):
                entry.pop("statement_url", None)
                entry.pop("statement_id", None)
            apply_metadata(entry, overrides)
            entry["id"] = display_id
            if include_all:
                entry["catalog_record"] = contest_id in managed_ids
        return list(entries.values())

    @app.get("/api/contests")
    def contests():
        return jsonify(archive_entries())

    @app.get("/admin/api/contests")
    def admin_contests():
        return jsonify(archive_entries(include_all=True))

    def contest_documents(contest_id):
        if not ID_PATTERN.fullmatch(contest_id):
            abort(404)
        entry = next((row for row in archive_entries(include_all=True) if row["id"] == contest_id), None)
        if not entry:
            abort(404)
        return entry, *contest_statement(entry)

    def contest_statement(entry):
        path = None
        statement = entry.get("statement_url")
        if statement:
            path = next(saved_files(data, STATEMENT_DIRECTORIES, f"{entry['statement_id']}.pdf"), None)
        elif entry.get("filename"):
            with database() as db:
                path = data / get_contest(db, entry["id"])["path"]
            if path.resolve() != path:
                path = None
            statement = url_for("pdf", contest_id=entry["id"])
        else:
            statement = entry.get("pdf_url")
        return statement, path

    def titled_problems(contest_id, path):
        titles = problem_titles.get(contest_id, {}).get("titles", {})
        return tuple(
            (label, re.sub(r"(?<!\\)\$([^$\n]+)\$", r"\\(\1\\)", titles.get(label, title or "")), start, end)
            for label, title, start, end in problem_index(path)
        ) if path else ()

    def statement_digest(path):
        with path.open("rb") as stream:
            return source_digest(stream)

    def statement_finished(db, contest_id, digest, label):
        return db.execute("SELECT 1 FROM finished_statements WHERE contest_id = ? AND digest = ? AND label = ?",
                          (contest_id, digest, label)).fetchone() is not None

    def is_statement_finished(contest_id, digest, label):
        with database() as db:
            return statement_finished(db, contest_id, digest, label)

    def set_statement_finished(db, contest_id, digest, label, finished):
        if finished:
            db.execute("INSERT OR IGNORE INTO finished_statements VALUES (?, ?, ?)", (contest_id, digest, label))
        else:
            db.execute("DELETE FROM finished_statements WHERE contest_id = ? AND digest = ? AND label = ?",
                       (contest_id, digest, label))

    def statement_fields(db, contest_id, digest, label):
        row = db.execute("SELECT fields FROM statement_headers WHERE contest_id = ? AND digest = ? AND label = ?",
                         (contest_id, digest, label)).fetchone()
        return dict.fromkeys(STATEMENT_HEADER_FIELDS) | (json.loads(row["fields"]) if row else {})

    def classification_fields(db, contest_id, digest, label, html):
        if html:
            revision = sha256(html.encode("utf-8")).hexdigest()
            row = db.execute("""SELECT tags, difficulty FROM problem_classifications
                WHERE contest_id = ? AND digest = ? AND label = ? AND statement_sha256 = ?""",
                             (contest_id, digest, label, revision)).fetchone()
            if row:
                return {"tags": json.loads(row["tags"]), "difficulty": row["difficulty"]}
        return {"tags": [], "difficulty": None}

    def pending_agent_jobs(queue, after):
        classification = queue == "classification"
        with database() as db:
            finished = {tuple(row) for row in db.execute("SELECT contest_id, digest, label FROM finished_statements")}
            completed = {tuple(row) for row in db.execute(
                "SELECT contest_id, digest, label, statement_sha256 FROM problem_classifications"
            )} if classification else finished
        finished_labels = {}
        if classification:
            if not finished:
                return
            for contest_id, digest, label in finished:
                finished_labels.setdefault(contest_id, {}).setdefault(digest, set()).add(label)
        deadline = monotonic() + CLASSIFICATION_SCAN_SECONDS
        last_scanned = None
        for entry in sorted(archive_entries(include_all=True), key=lambda entry: entry["id"]):
            contest_id = entry["id"]
            if (contest_id, "~") <= after or (classification and contest_id not in finished_labels):
                continue
            if classification and last_scanned and monotonic() >= deadline:
                yield None, (last_scanned, "~")
                return
            last_scanned = contest_id
            _, path = contest_statement(entry)
            if not path:
                continue
            try:
                digest = cached_source_digest(path)
            except OSError:
                continue
            if classification:
                candidates = [(label, "") for label in sorted(finished_labels[contest_id].get(digest, ()))]
            else:
                candidates = [(label, title) for label, title, _, _ in sorted(titled_problems(contest_id, path))]
            for label, title in candidates:
                if (contest_id, label) <= after:
                    continue
                job = {"contest_id": contest_id, "contest_title": entry["title"], "label": label,
                       "title": title, "source_sha256": digest}
                if classification:
                    html = read_html(html_path(data, digest, label))
                    if not html:
                        continue
                    revision = sha256(html.encode("utf-8")).hexdigest()
                    if (contest_id, digest, label, revision) in completed:
                        continue
                    body, extracted_samples = split_sample_html(html)
                    with database() as db:
                        fields = statement_fields(db, contest_id, digest, label)
                    title = fields["problem_name"] or problem_titles.get(contest_id, {}).get("titles", {}).get(label, "")
                    job.update(title=title, statement_html=body, statement_sha256=revision,
                               samples=fields.get("samples", extracted_samples),
                               time_limit=fields["time_limit"], memory_limit=fields["memory_limit"],
                               problem_url=url_for("problem_page", contest_id=contest_id, label=label),
                               update_url=url_for("update_problem_classification", contest_id=contest_id, label=label))
                else:
                    if (contest_id, digest, label) in completed:
                        continue
                    job.update(pdf_url=url_for("problem_pdf", contest_id=contest_id, label=label),
                               update_url=url_for("update_problem_statement", contest_id=contest_id, label=label))
                yield job, (contest_id, label)

    def active_agent_prompt(queue):
        with database() as db:
            if queue == "classification":
                row = db.execute("SELECT body FROM agent_prompts WHERE is_classification_default = 1").fetchone()
                return row["body"] if row else DEFAULT_CLASSIFICATION_PROMPT
            row = db.execute("SELECT body FROM agent_prompts WHERE is_transcription_default = 1").fetchone()
        return row["body"] if row else DEFAULT_STATEMENT_PROMPT

    @app.get("/admin/agent/prompt")
    def edit_agent_prompt():
        with database() as db:
            prompts = db.execute("""SELECT * FROM agent_prompts
                ORDER BY is_transcription_default DESC, name COLLATE NOCASE, id""").fetchall()
        return render_template("prompt.html", prompts=prompts, status=request.args.get("status"))

    @app.route("/admin/agent/prompt/new", methods=["GET", "POST"], defaults={"prompt_id": None})
    @app.route("/admin/agent/prompt/<int:prompt_id>", methods=["GET", "POST"])
    def save_agent_prompt(prompt_id):
        if request.method == "GET":
            with database() as db:
                prompt = db.execute("SELECT * FROM agent_prompts WHERE id = ?", (prompt_id,)).fetchone()
            if prompt_id is not None and prompt is None:
                abort(404)
            return render_template("prompt_edit.html", prompt=prompt,
                                   csrf_token=session.setdefault("csrf", token_urlsafe(32)))
        if not valid_csrf(request.form.get("csrf")):
            abort(403)
        name = request.form.get("name", "").strip()
        purpose = request.form.get("purpose", "").strip()
        body = request.form.get("body", "")
        if not name or not body.strip():
            raise Invalid("Enter a prompt name and instructions.")
        transcription = request.form.get("is_transcription_default") == "1"
        classification = request.form.get("is_classification_default") == "1"
        with database(write=True) as db:
            if prompt_id is not None and not db.execute(
                "SELECT 1 FROM agent_prompts WHERE id = ?", (prompt_id,)
            ).fetchone():
                abort(404)
            if transcription:
                db.execute("UPDATE agent_prompts SET is_transcription_default = 0 WHERE is_transcription_default = 1")
            if classification:
                db.execute("UPDATE agent_prompts SET is_classification_default = 0 WHERE is_classification_default = 1")
            if prompt_id is None:
                db.execute("""INSERT INTO agent_prompts
                    (name, purpose, body, is_transcription_default, is_classification_default)
                    VALUES (?, ?, ?, ?, ?)""", (name, purpose, body, transcription, classification))
            else:
                db.execute("""UPDATE agent_prompts SET name = ?, purpose = ?, body = ?,
                    is_transcription_default = ?, is_classification_default = ? WHERE id = ?""",
                           (name, purpose, body, transcription, classification, prompt_id))
        return redirect(url_for("edit_agent_prompt", status="saved"), code=303)

    @app.post("/admin/agent/prompt/<int:prompt_id>/delete")
    def delete_agent_prompt(prompt_id):
        if not valid_csrf(request.form.get("csrf")):
            abort(403)
        with database(write=True) as db:
            if not db.execute("DELETE FROM agent_prompts WHERE id = ?", (prompt_id,)).rowcount:
                abort(404)
        return redirect(url_for("edit_agent_prompt", status="deleted"), code=303)

    @app.get("/admin/agent")
    def agent_jobs():
        as_json = agent_json_requested()
        queue = request.args.get("queue", "transcription")
        if queue not in {"transcription", "classification"}:
            raise Invalid("Choose the transcription or classification queue.")
        limit = request.args.get("limit", "1" if as_json else "20")
        if not re.fullmatch(r"(?:[1-9]|[1-4][0-9]|50)", limit):
            raise Invalid("Use a limit between 1 and 50.")
        limit = int(limit)
        cursor = request.args.get("after", "")
        after = ("", "")
        if cursor:
            contest_id, _, label = cursor.partition("/")
            if not ID_PATTERN.fullmatch(contest_id) or not (
                re.fullmatch(r"[A-Z]", label) or (queue == "classification" and label == "~")
            ):
                raise Invalid("Use the after cursor returned by the queue.")
            after = (contest_id, label)
        jobs = []
        next_cursor = None
        last_job = None
        for job, position in pending_agent_jobs(queue, after):
            if job is None:
                next_cursor = "/".join(position)
                break
            if len(jobs) == limit:
                next_cursor = "/".join(last_job)
                break
            jobs.append(job)
            last_job = position
        if g.get("agent_token_authenticated"):
            csrf = None
            auth_instruction = "Send the same X-Archive-Agent-Token header with every agent request."
        else:
            csrf = session.setdefault("csrf", token_urlsafe(32))
            auth_instruction = ("Use the same signed-in session. On PATCH, send X-Archive-Request: 1 "
                                "and set X-Archive-CSRF to csrf_token.")
        guidance = active_agent_prompt(queue)
        if queue == "transcription":
            guidance = guidance.replace("Refer to the PDF for figures that cannot be represented in text.", "")
        classification_instructions = (guidance, *CLASSIFICATION_INSTRUCTIONS)
        if as_json:
            if queue == "classification":
                instructions = (auth_instruction, *classification_instructions)
            else:
                instructions = (
                    auth_instruction,
                    "Download the problem-only PDF using pdf_url and use it as the source for the transcription.",
                    STATEMENT_HEADER_INSTRUCTIONS,
                    STATEMENT_SAMPLE_INSTRUCTIONS,
                    guidance,
                    STATEMENT_TYPOGRAPHY_INSTRUCTIONS,
                    STATEMENT_LIST_INSTRUCTIONS,
                    STATEMENT_FIGURE_INSTRUCTIONS,
                    "Send the five header fields, samples, figures, statement_html, and source_sha256 to update_url using PATCH.",
                    "Fetch the queue again after a successful update. An empty jobs array means no pending work after the current cursor.",
                )
            response = jsonify(queue=queue, instructions=instructions, jobs=jobs,
                               csrf_token=csrf, next_cursor=next_cursor)
            response.vary.add("Accept")
            return response
        signed_in = app.config["ADMIN_PASSWORD_HASH"] and admin_signed_in()
        prompt_header = quote(f"X-Archive-Agent-Token: {agent_token(create=True)}") if signed_in else None
        return render_template("agent.html", jobs=jobs, queue=queue, prompt_header=prompt_header,
                               classification_instructions=classification_instructions,
                               formatting=guidance, header_instructions=STATEMENT_HEADER_INSTRUCTIONS,
                               typography_instructions=STATEMENT_TYPOGRAPHY_INSTRUCTIONS,
                               sample_instructions=STATEMENT_SAMPLE_INSTRUCTIONS, list_instructions=STATEMENT_LIST_INSTRUCTIONS,
                               figure_instructions=STATEMENT_FIGURE_INSTRUCTIONS,
                               csrf_token=csrf,
                               next_cursor=next_cursor, limit=limit)

    @app.get("/contests/<contest_id>")
    def contest_page(contest_id):
        entry, statement, path = contest_documents(contest_id)
        problems = titled_problems(contest_id, path)
        return render_template("contest.html", contest=entry, statement=statement,
                               problems=problems, level_labels=LEVELS,
                               has_title_math=any(r"\(" in title for _, title, _, _ in problems))

    def get_problem(contest_id, label):
        if not re.fullmatch(r"[A-Z]", label):
            abort(404)
        entry, _, path = contest_documents(contest_id)
        problems = titled_problems(contest_id, path)
        problem = next((problem for problem in problems if problem[0] == label), None)
        if problem is None:
            abort(404)
        return entry, path, problem

    def read_problem_statements(contest_id, path, problems):
        try:
            stream = path.open("rb")
        except OSError:
            abort(404)
        with stream:
            digest = source_digest(stream)
            pdf = None

            def load_pdf():
                nonlocal pdf
                if pdf is None:
                    pdf = PdfReader(stream)
                return pdf

            statements = []
            with database() as db:
                for label, title, start, end in problems:
                    try:
                        html = problem_html(data, digest, label, start, end, load_pdf)
                    except (OSError, ValueError, IndexError, PdfReadError):
                        app.logger.warning("Could not transcribe %s problem %s", contest_id, label, exc_info=True)
                        html = None
                    fields = statement_fields(db, contest_id, digest, label)
                    fields.update(classification_fields(db, contest_id, digest, label,
                                                        read_html(html_path(data, digest, label))))
                    html, extracted_samples = split_sample_html(html)
                    fields.setdefault("samples", extracted_samples)
                    fields["figures"] = figure_links(contest_id, label, fields.get("figures", []))
                    display_html = embed_figures(html, fields["figures"]) or ""
                    parts = SAMPLE_MARKER.split(display_html)
                    statements.append({"label": label, "title": fields["problem_name"] or title,
                                       "html": html or None, "display_parts": parts, "fields": fields})
            return digest, statements

    @app.get("/contests/<contest_id>/problems")
    def contest_problems_page(contest_id):
        entry, _, path = contest_documents(contest_id)
        problems = titled_problems(contest_id, path)
        digest, statements = read_problem_statements(contest_id, path, problems) if problems else (None, [])
        csrf = session.setdefault("csrf", token_urlsafe(32)) if digest and admin_signed_in() else None
        return render_template("contest_problems.html", contest=entry, problems=statements,
                               source_sha256=digest, csrf_token=csrf)

    @app.post("/admin/contests/<contest_id>/problems/mark-unfinished")
    def mark_contest_statements_unfinished(contest_id):
        if not admin_signed_in() or not valid_csrf(request.form.get("csrf")):
            abort(403)
        entry, _, path = contest_documents(contest_id)
        if not path:
            abort(404)
        digest = statement_digest(path)
        if request.form.get("source_sha256") != digest:
            return jsonify(error="The source PDF changed. Reload the contest problems page."), 409
        with database(write=True) as db:
            db.execute("DELETE FROM finished_statements WHERE contest_id = ? AND digest = ?", (entry["id"], digest))
        flash("All statements in this contest are marked unfinished.", "contest-statement-status")
        return redirect(url_for("contest_problems_page", contest_id=entry["id"]), code=303)

    @app.get("/contests/<contest_id>/problems/<label>")
    def problem_page(contest_id, label):
        entry, path, problem = get_problem(contest_id, label)
        digest, (statement,) = read_problem_statements(contest_id, path, (problem,))
        csrf = session.setdefault("csrf", token_urlsafe(32)) if admin_signed_in() else None
        return render_template("problem.html", contest=entry, label=label, title=statement["title"], problem=statement,
                               finished_statement=is_statement_finished(contest_id, digest, label), source_sha256=digest,
                               csrf_token=csrf, statement=url_for("problem_pdf", contest_id=contest_id, label=label))

    @app.post("/admin/contests/<contest_id>/problems/<label>/finished")
    def update_statement_finished(contest_id, label):
        if not valid_csrf(request.form.get("csrf")):
            abort(403)
        _, path, _ = get_problem(contest_id, label)
        digest = statement_digest(path)
        if request.form.get("source_sha256") != digest:
            return jsonify(error="The source PDF changed. Reload the problem page."), 409
        finished = request.form.get("finished_statement")
        if finished not in {"true", "false"}:
            raise Invalid("Send finished_statement as true or false.")
        with database(write=True) as db:
            set_statement_finished(db, contest_id, digest, label, finished == "true")
        return redirect(url_for("problem_page", contest_id=contest_id, label=label), code=303)

    def figure_links(contest_id, label, figures):
        return [
            {**figure, "url": url_for("problem_figure", contest_id=contest_id, label=label, number=number)}
            for number, figure in enumerate(figures, 1)
        ]

    def problem_response(contest_id, label, title, html, finished, fields):
        return jsonify(contest_id=contest_id, label=label, title=title, statement_html=html, finished_statement=finished,
                       pdf_url=url_for("problem_pdf", contest_id=contest_id, label=label), **fields)

    @app.get("/api/contests/<contest_id>/problems/<label>")
    def problem_statement(contest_id, label):
        _, path, problem = get_problem(contest_id, label)
        digest, (statement,) = read_problem_statements(contest_id, path, (problem,))
        return problem_response(contest_id, label, problem[1], statement["html"],
                                is_statement_finished(contest_id, digest, label), statement["fields"])

    @app.patch("/admin/api/contests/<contest_id>/problems/<label>")
    def update_problem_statement(contest_id, label):
        _, path, (_, title, start, end) = get_problem(contest_id, label)
        payload = request.get_json(silent=True)
        html = payload.get("statement_html") if isinstance(payload, dict) else None
        if not isinstance(html, str) or not (html := validate_html(html)):
            raise Invalid("Provide statement_html with text blocks, lists, and optional numbered <figure> and <sample> markers.")
        digest = statement_digest(path)
        if "source_sha256" in payload and payload["source_sha256"] != digest:
            return jsonify(error="The source PDF changed. Fetch the job again."), 409
        fields = {}
        for field in STATEMENT_HEADER_FIELDS:
            if field not in payload:
                continue
            value = payload[field]
            if value is not None and not isinstance(value, str):
                raise Invalid(f"{field} must be a string or null.")
            fields[field] = (value.strip() or None) if isinstance(value, str) else None

        html, extracted_samples = split_sample_html(html)
        if "samples" in payload:
            samples = payload["samples"]
            if not isinstance(samples, list) or any(
                not isinstance(pair, dict) or set(pair) != {"input", "output"}
                or any(value is not None and not isinstance(value, str) for value in pair.values())
                for pair in samples
            ):
                raise Invalid("Provide samples as an array of objects with input and output strings or null.")
            fields["samples"] = samples
        elif extracted_samples:
            fields["samples"] = extracted_samples

        if "figures" in payload:
            try:
                fields["figures"] = validate_figures(payload["figures"], end - start)
            except ValueError as error:
                raise Invalid(str(error)) from error

        target = html_path(data, digest, label)
        with database(write=True) as db:
            saved = statement_fields(db, contest_id, digest, label)
            if "samples" not in saved and "samples" not in fields:
                _, previous_samples = split_sample_html(read_html(target))
                if previous_samples:
                    fields["samples"] = previous_samples
            saved.update(fields)
            sample_references = [int(number) for number in SAMPLE_MARKER.findall(html)]
            if sample_references and sample_references != list(range(1, len(saved.get("samples", [])) + 1)):
                raise Invalid("Use one numbered <sample> marker per sample in array order.")
            references = {int(number) for number in FIGURE_MARKER.findall(html)}
            figure_numbers = set(range(1, len(saved.get("figures", [])) + 1))
            if references - figure_numbers or ("figures" in fields and references != figure_numbers):
                raise Invalid("Match the numbered <figure> markers to the figures array.")
            save_html(target, html)
            if fields:
                db.execute("""INSERT INTO statement_headers VALUES (?, ?, ?, ?)
                    ON CONFLICT(contest_id, digest, label) DO UPDATE SET fields = excluded.fields""",
                           (contest_id, digest, label, json.dumps(saved)))
            set_statement_finished(db, contest_id, digest, label, True)
            saved.update(classification_fields(db, contest_id, digest, label, read_html(target)))
        saved.setdefault("samples", [])
        saved["figures"] = figure_links(contest_id, label, saved.get("figures", []))
        return problem_response(contest_id, label, title, html or None, True, saved)

    @app.patch("/admin/api/contests/<contest_id>/problems/<label>/classification")
    def update_problem_classification(contest_id, label):
        _, path, _ = get_problem(contest_id, label)
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            raise Invalid("Provide tags, difficulty, and both job hashes as JSON.")
        tags = payload.get("tags")
        if not isinstance(tags, list) or not tags or any(not isinstance(tag, str) or not tag.strip() for tag in tags):
            raise Invalid("Provide at least one tag as an array of strings.")
        tags = list(dict.fromkeys(" ".join(tag.lower().split()) for tag in tags))
        difficulty = payload.get("difficulty")
        if not isinstance(difficulty, str) or difficulty not in CLASSIFICATION_DIFFICULTIES:
            raise Invalid("Choose easy, medium, or hard.")
        digest = statement_digest(path)
        with database(write=True) as db:
            if not statement_finished(db, contest_id, digest, label):
                return jsonify(error="The statement is unfinished. Fetch the classification queue again."), 409
            html = read_html(html_path(data, digest, label))
            revision = sha256(html.encode("utf-8")).hexdigest() if html else None
            if not revision or payload.get("source_sha256") != digest or payload.get("statement_sha256") != revision:
                return jsonify(error="The saved statement changed. Fetch the classification job again."), 409
            db.execute("""INSERT INTO problem_classifications VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(contest_id, digest, label) DO UPDATE SET
                    statement_sha256 = excluded.statement_sha256, tags = excluded.tags, difficulty = excluded.difficulty""",
                       (contest_id, digest, label, revision, json.dumps(tags), difficulty))
        return jsonify(contest_id=contest_id, label=label, tags=tags, difficulty=difficulty)

    @app.get("/api/contests/<contest_id>/problems/<label>/figures/<int:number>.svg")
    def problem_figure(contest_id, label, number):
        _, path, (_, _, start, _) = get_problem(contest_id, label)
        digest = statement_digest(path)
        with database() as db:
            figures = statement_fields(db, contest_id, digest, label).get("figures", [])
        if not 1 <= number <= len(figures):
            abort(404)
        figure = figures[number - 1]
        try:
            svg = crop_figure_svg(path, start + figure["page"] - 1, figure["bbox"])
        except (OSError, ValueError, IndexError, RuntimeError):
            app.logger.warning("Could not crop figure %s for %s problem %s", number, contest_id, label, exc_info=True)
            abort(404)
        response = Response(svg, mimetype="image/svg+xml")
        response.headers["Content-Security-Policy"] = "default-src 'none'; img-src data:; style-src 'unsafe-inline'; sandbox"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/api/contests/<contest_id>/problems/<label>/pdf")
    def problem_pdf(contest_id, label):
        _, path, (_, _, start, end) = get_problem(contest_id, label)
        try:
            with path.open("rb") as stream:
                statement = extract_problem(PdfReader(stream), start, end)
        except (OSError, ValueError, PdfReadError):
            abort(404)
        return send_file(statement, mimetype="application/pdf",
                         download_name=f"{contest_id}-problem-{label}.pdf", max_age=0)

    @app.get("/api/contests/<contest_id>")
    def contest(contest_id):
        for entry in archive_entries():
            if entry["id"] == contest_id:
                return jsonify(entry)
        abort(404)

    @app.get("/api/contests/<contest_id>/pdf")
    def pdf(contest_id):
        with database() as db:
            row = get_contest(db, contest_id)
        path = data / row["path"]
        if not path.is_file() or path.resolve() != path or is_tutorial_path(path):
            abort(404)
        return send_file(path, mimetype="application/pdf", download_name=row["filename"],
                         as_attachment=request.args.get("download") == "1", max_age=0)

    @app.post("/admin/api/inspect")
    def infer():
        files = request.files.getlist("files")
        if not 1 <= len(files) <= BATCH_LIMIT:
            raise Invalid(f"Choose 1 to {BATCH_LIMIT} PDF files.")
        sync_directory()
        with database() as db:
            existing = {row[0] for row in db.execute("SELECT id FROM contests UNION SELECT current_id FROM contest_renames")}
            existing.update(deleted_contest_ids(db))
        results = []
        for upload in files:
            try:
                _, filename, inferred = read_upload(upload)
            except Invalid as exc:
                results.append({"error": str(exc)})
                continue
            inferred["id"] = next_id(inferred["id"], existing)
            existing.add(inferred["id"])
            results.append({**inferred, "filename": filename})
        return jsonify(results)

    @app.post("/admin/api/contests")
    def create():
        files = request.files.getlist("files")
        try:
            records = json.loads(request.form.get("records", "[]"))
        except ValueError as exc:
            raise Invalid("Provide valid contest details.") from exc
        if not isinstance(records, list) or not 1 <= len(files) <= BATCH_LIMIT or len(records) != len(files):
            raise Invalid(f"Provide details for each of 1 to {BATCH_LIMIT} PDF files.")
        ids = [validate(fields) for fields in records]
        sync_directory()
        paths = []
        created = []
        try:
            with database(write=True) as db:
                for fields, upload in zip(ids, files):
                    contest_id = fields[0]
                    if contest_deleted(db, contest_id) or db.execute("SELECT id FROM contests WHERE id = ? UNION "
                                  "SELECT current_id FROM contest_renames WHERE current_id = ?",
                                  (contest_id, contest_id)).fetchone():
                        raise Invalid(f'The ID "{contest_id}" is already in use.')
                    try:
                        content, filename, inferred = read_upload(upload)
                    except Invalid as exc:
                        raise Invalid(f"{upload.filename}: {exc}") from exc
                    path = store_upload(content, paths)
                    db.execute("""INSERT INTO contests (id, title, year, region, date, path, filename, pages)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)""", (*fields, path, filename, inferred["pages"]))
                    created.append(public(get_contest(db, contest_id)))
        except Exception:
            for path in paths:
                remove_managed(path)
            raise
        return jsonify(created), 201

    @app.patch("/admin/api/contests/<contest_id>")
    def update(contest_id):
        new_id, title, year, level, contest_date = validate(request.form.to_dict())
        catalog = read_json(data, CATALOG_FILE, {"contests": []})
        editions = {row["id"]: row for row in catalog["contests"]}
        aliases = {alias: key for key, alias in OPEN_ALIASES.items() if key in editions}
        area = request.form.get("area")
        if area is not None and len(area) > 120:
            raise Invalid("Enter a region of up to 120 characters.")
        replacement = request.files.get("file")
        new_pdf = read_upload(replacement) if replacement and replacement.filename else None
        paths = []
        old_path = None
        moved = {}
        created_sidecars = []
        try:
            with database(write=True) as db:
                source_id = source_contest_id(db, contest_id)
                if contest_deleted(db, source_id):
                    abort(404)
                catalog_row = editions.get(aliases.get(source_id, source_id))
                current = db.execute("SELECT * FROM contests WHERE id = ?", (source_id,)).fetchone()
                if current is None and catalog_row is None:
                    abort(404)
                existing = db.execute("SELECT * FROM contest_metadata WHERE id = ?", (source_id,)).fetchone()
                renamed = new_id != contest_id
                if renamed:
                    in_database = db.execute(
                        "SELECT id FROM contests WHERE id = ? UNION "
                        "SELECT current_id FROM contest_renames WHERE current_id = ?",
                        (new_id, new_id),
                    ).fetchone()
                    if new_id != source_id and (new_id in editions or new_id in aliases or in_database
                                                or contest_deleted(db, new_id)):
                        raise Invalid(f'The ID "{new_id}" is already in use.')
                    candidates = set()
                    for old_id in {contest_id, aliases.get(source_id, source_id)}:
                        for extension in (".pdf", ".reclassified"):
                            candidates.update(saved_files(data, STATEMENT_DIRECTORIES + TUTORIAL_DIRECTORIES,
                                                          old_id + extension))
                    if catalog_row:
                        for directories in (STATEMENT_DIRECTORIES, TUTORIAL_DIRECTORIES):
                            if any(path.parent in {data / folder for folder in directories} and path.suffix == ".pdf"
                                   for path in candidates):
                                continue
                            for alias in catalog_row.get("document_aliases", ()):
                                matches = list(saved_files(data, directories, f"{alias}.pdf"))
                                if matches:
                                    candidates.add(matches[0])
                                    candidates.update(saved_files(data, directories, f"{alias}.reclassified"))
                                    break
                    if current is not None and not new_pdf:
                        path = data / current["path"]
                        if path.is_file() and path.resolve() == path:
                            candidates.add(path)
                    sidecars = {path.with_suffix(".json") for path in candidates if path.suffix == ".pdf"}
                    candidates.update(path for path in sidecars if path.is_file() and path.resolve() == path)
                    for origin in sorted(candidates):
                        target = origin.with_name(new_id + origin.suffix)
                        if origin == target:
                            continue
                        try:
                            os.link(origin, target)
                        except FileExistsError as error:
                            raise Invalid(f'A linked file named "{target.name}" already exists.') from error
                        moved[origin] = target
                        if target.suffix == ".pdf":
                            original_path = str(origin.relative_to(data))
                            if original_path in open_contests and not origin.with_suffix(".json").is_file():
                                sidecar = target.with_suffix(".json")
                                try:
                                    with sidecar.open("x", encoding="utf-8") as stream:
                                        created_sidecars.append(sidecar)
                                        json.dump(open_contests[original_path], stream)
                                except FileExistsError as error:
                                    raise Invalid(f'A linked file named "{sidecar.name}" already exists.') from error
                            db.execute("INSERT OR IGNORE INTO imported VALUES (?)",
                                       (str(target.relative_to(data)),))
                    if catalog_row:
                        db.execute("DELETE FROM contest_renames WHERE source_id = ?", (source_id,))
                        if new_id != source_id:
                            db.execute("INSERT INTO contest_renames VALUES (?, ?)", (source_id, new_id))
                if renamed:
                    db.execute("UPDATE finished_statements SET contest_id = ? WHERE contest_id = ?", (new_id, contest_id))
                    db.execute("UPDATE statement_headers SET contest_id = ? WHERE contest_id = ?", (new_id, contest_id))
                    db.execute("UPDATE problem_classifications SET contest_id = ? WHERE contest_id = ?", (new_id, contest_id))
                db_id = source_id if catalog_row else new_id
                if area is None:
                    area = existing["area"] if existing else (catalog_row or {}).get("area")
                area = area_label(area) or None
                if current is not None:
                    old_path = current["path"]
                    path, filename, pages, sample = (current[key] for key in ("path", "filename", "pages", "sample"))
                    if new_pdf:
                        content, filename, inferred = new_pdf
                        path = store_upload(content, paths, new_id if renamed else None)
                        if renamed:
                            filename = Path(path).name
                        pages, sample = inferred["pages"], 0
                    if (data / path) in moved:
                        path = str(moved[data / path].relative_to(data))
                        filename = Path(path).name
                    db.execute("""UPDATE contests SET id = ?, title = ?, year = ?, region = ?,
                        path = ?, filename = ?, pages = ?, sample = ? WHERE id = ?""",
                        (db_id, title, year, level, path, filename, pages, sample, source_id))
                elif new_pdf:
                    content, filename, inferred = new_pdf
                    path = store_upload(content, paths, new_id if renamed else None)
                    if renamed:
                        filename = Path(path).name
                    db.execute("""INSERT INTO contests (id, title, year, region, path, filename, pages)
                        VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        (db_id, title, year, level, path, filename, inferred["pages"]))
                db.execute("DELETE FROM contest_metadata WHERE id = ?", (source_id,))
                if "date" not in request.form and existing:
                    contest_date = existing["date"]
                elif "date" in request.form and contest_date is None:
                    contest_date = ""
                prefer_upload = int(bool(new_pdf or (existing and existing["prefer_upload"])))
                db.execute("""INSERT INTO contest_metadata (id, title, year, region, area, prefer_upload, date)
                    VALUES (?, ?, ?, ?, ?, ?, ?)""", (db_id, title, year, level, area, prefer_upload, contest_date))
        except Exception:
            for target in [*moved.values(), *created_sidecars]:
                target.unlink(missing_ok=True)
            for path in paths:
                remove_managed(path)
            raise
        for origin in moved:
            try:
                origin.unlink(missing_ok=True)
            except OSError:
                app.logger.exception("Could not remove old contest file %s", origin)
        if new_pdf and old_path:
            remove_managed(old_path)
        return jsonify(id=new_id, title=title, year=year, region=level, area=area)

    @app.delete("/admin/api/contests/<contest_id>")
    def delete(contest_id):
        editions = {row["id"]: row for row in read_json(data, CATALOG_FILE, {})["contests"]}
        open_sources = {alias: key for key, alias in OPEN_ALIASES.items() if key in editions}
        with database(write=True) as db:
            source_id = source_contest_id(db, contest_id)
            catalog_id = open_sources.get(source_id, source_id)
            if contest_deleted(db, source_id):
                abort(404)
            edition = editions.get(catalog_id)
            if edition is None:
                get_contest(db, contest_id)
            related = {contest_id, source_id, catalog_id}
            if edition:
                related.update(edition.get("document_aliases", ()))
                if alias := OPEN_ALIASES.get(catalog_id):
                    related.add(alias)
            related.update(display for source, display in contest_renames(db).items() if source in related)
            paths = []
            for key in related:
                db.execute("INSERT OR IGNORE INTO deleted_contests VALUES (?)", (key,))
                paths.extend(row[0] for row in db.execute("SELECT path FROM contests WHERE id = ?", (key,)))
                db.execute("DELETE FROM contests WHERE id = ?", (key,))
                db.execute("DELETE FROM contest_metadata WHERE id = ?", (key,))
                db.execute("DELETE FROM finished_statements WHERE contest_id = ?", (key,))
                db.execute("DELETE FROM statement_headers WHERE contest_id = ?", (key,))
                db.execute("DELETE FROM problem_classifications WHERE contest_id = ?", (key,))
                db.execute("DELETE FROM contest_renames WHERE source_id = ?", (key,))
        for path in paths:
            remove_managed(path)
        return "", 204

    return app


if __name__ == "__main__":
    create_app().run(host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8000")))
