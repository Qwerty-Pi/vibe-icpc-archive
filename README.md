# ICPC Archive

A browser-based archive for ICPC contest problemsets. Browse, search, filter, view, and download PDFs. Add or edit a contest with its own ID, or review and import a batch of PDFs.

## Run locally

Requires Python 3.10 or later.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python app.py
```

Open [localhost:8000](http://localhost:8000) to browse, or [localhost:8000/admin/](http://localhost:8000/admin/) to manage contests. Set `PORT` to change the port and `HOST` to change the listen address. Browsing and management are available without signing in when `ICPC_ADMIN_PASSWORD_HASH` is unset. For a shared deployment, require sign-in at `/admin/login` by setting `ICPC_SECRET_KEY` to a persistent random secret and `ICPC_ADMIN_PASSWORD_HASH` to a Werkzeug password hash. `ICPC_ADMIN_USERNAME` defaults to `archive`.

```sh
export ICPC_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
export ICPC_ADMIN_PASSWORD_HASH="$(python -c 'from getpass import getpass; from werkzeug.security import generate_password_hash; print(generate_password_hash(getpass()))')"
python app.py
```

## Add PDFs

- Drop PDFs into `data/` or any non-hidden subdirectory and refresh the archive. The first scan assigns each imported file a unique ID. Demonstration PDFs for all five levels are included under `data/examples/`. Remove that directory to hide the demonstrations.
- The example catalog spans two pages. The additional fixtures are under `data/examples/pagination/`, and Pagination Demo 24 includes a problem that continues onto a second PDF page.
- Use **Add contest** or **Bulk upload** to inspect PDFs and review suggested titles, IDs, years, and types before saving. The title heuristic uses PDF metadata, first-page text, and the filename. Scans without searchable text use metadata or the filename.
- Use **Edit contest** in the admin contest menu to change the title, year, level, or region and optionally attach a statement PDF. The admin list includes imported contests without PDFs. IDs can be changed for imported and local contests. Renaming also renames linked saved files. Local contests can be deleted. Contest IDs are lowercase and unique. Editing an ID changes the item's URL.
- A bulk upload accepts up to 30 files, with a limit of 25 MB per PDF and 100 MB per request. Use several batches for larger collections.

Set `ICPC_DATA_DIR` to use another data directory. Back up that whole directory, including `.archive.sqlite3` and `.uploads/`, to retain PDFs and edited metadata. Deleting or replacing a PDF uploaded through the website removes the old uploaded file. The archive retains PDFs supplied directly through the filesystem and records deleted entries so a later scan cannot silently bring them back.

Write endpoints under `/admin/api/` require an authenticated session and the `X-Archive-Request` and `X-Archive-CSRF` headers supplied by the admin interface.

## Split a contest PDF

```sh
python tools/split_contest_pdf.py contest.pdf /tmp/contest-problems
```

The script writes files such as `problem-A.pdf` using bookmarks or problem headings in a local PDF. Each range ends at the next detected problem or the end of the booklet. The archive uses the same ranges in its problem readers. Scanned pages without bookmarks or searchable headings may need OCR before splitting.

## Generate HTML problem statements

```sh
python tools/parse_contest_pdf.py contest.pdf --data-dir data
```

The script stores one HTML fragment per detected problem under `.problem-html/` in the archive data directory. The problem page also generates missing fragments on first view, displays them with MathJax, and includes the original problem PDF for figures and equations the text extractor cannot recover.

## Problem statement API

- `GET /api/contests/{contest_id}/problems/{label}` returns `contest_id`, `label`, `title`, `statement_html`, `finished_statement`, and `pdf_url`. The HTML is a MathJax-ready fragment or `null` when no transcription is available.
- `PATCH /admin/api/contests/{contest_id}/problems/{label}` accepts JSON such as `{"statement_html":"<p>Updated statement.</p>"}` and returns the updated statement. The fragment accepts `p`, `h3`, and text-only `pre` elements, `ul` or `ol` lists of `li` items, and numbered `figure` and `sample` markers, all without attributes. Use `i` for italic text in paragraphs, headings, and list items. Put a sublist inside its parent `li`. Use MathJax delimiters inside paragraph text.

The statement API exposes five separate header fields: `problem_name`, `input_limit`, `output_limit`, `time_limit`, and `memory_limit`. Send each as a string using the value and units printed in the PDF, or `null` if the header is absent. Omitting a field in PATCH preserves its saved value. Input and output header values can be filenames or standard streams. Keep the body’s Input and Output sections in `statement_html`.

Sample I/O is returned separately as `samples`, an ordered array such as `[{"input":"4\n","output":"5\n"}]`. Put sample explanations in `statement_html` and preserve sample whitespace exactly in the JSON strings. Use `null` for a missing side and `[]` for no samples. For interactive transcripts, use blank lines in each column to align judge input and contestant output by turn. Omitting `samples` in PATCH preserves existing samples when the submitted HTML contains no sample blocks. Older HTML with recognizable sample headings and code blocks is separated on read.

To embed a PDF figure, add <code>&lt;figure&gt;1&lt;/figure&gt;</code> to `statement_html` and send a corresponding `figures` array, for example `[{"page":1,"bbox":[0.12,0.30,0.82,0.58],"alt":"Diagram of the route","caption":"Figure 1"}]`. Page numbers start at 1 in the problem-only PDF. The bounding box is measured from the displayed page’s top-left, with horizontal coordinates divided by page width and vertical coordinates divided by page height. The archive serves the crop as SVG and returns its URL in the figure metadata.

The read endpoint follows the archive's sign-in settings. PATCH accepts an admin session with write headers or the scoped agent token below. Edits are tied to the current PDF. Running the parser again for that PDF regenerates its saved HTML.

## Agent jobs

Open `/admin/agent` in a signed-in browser and use **Copy prompt** to paste the instructions and literal agent token into a terminal agent. The archive generates and stores a token on the first signed-in visit if one has not been configured. To provide your own token, set `ICPC_AGENT_TOKEN` on the server. On the VPS, set it in `/etc/icpc/admin.env` and restart `icpc.service`.

Use the prompt gallery at `/admin/agent/prompt` to create, preview, edit, and delete prompts. A prompt has a name, an optional purpose, and its instructions. Select **Use for statement transcription** on a prompt to use its instructions in the copied terminal prompt and transcription jobs JSON. Select **Use for tags and difficulty** to customize classification guidance in the terminal prompt and classification jobs JSON. Each queue uses its built-in guidance when no gallery prompt is selected.

The token grants access to the queue, problem-only PDFs, and HTML statement updates. For session-based clients, send the existing session cookie and use the returned CSRF token on writes.

1. Download the job's `pdf_url` using the same credentials.
2. Follow the returned `instructions` to transcribe the statement.
3. Place `<sample>1</sample>`, `<sample>2</sample>`, and subsequent markers where the corresponding samples appear in the PDF. Keep each sample's explanation directly after its marker. Send the five header fields, `samples`, `figures`, `statement_html`, and `source_sha256` to the job's `update_url` using PATCH. Copy `source_sha256` from the job. Send `Content-Type: application/json`. Session-based clients also send `X-Archive-Request: 1` and `X-Archive-CSRF` set to the returned `csrf_token`.
4. Fetch the queue again. The updated problem drops out of the queue.

The queue shows indexed problems with local PDFs whose **Finished statement** flag is off. Existing statements start unfinished, including HTML generated from a PDF. Submitting HTML through the update endpoint marks it finished. Admins can toggle the flag on the problem page. Turning it off returns the problem to the queue and preserves the saved HTML. Listing and downloading jobs leave them pending. `limit` accepts 1–50, and `after` accepts the returned `next_cursor` for pagination. Jobs are listed without being reserved for a particular agent.

On a contest’s all-problems page, admins can use **Mark all statements unfinished** to return the entire contest to the transcription queue while retaining the saved statements, samples, and figures.

### Tags and difficulty

Select **Tags and difficulty** on `/admin/agent`, or fetch `GET /admin/agent?queue=classification&format=json`. Only problems marked **Finished statement** with saved HTML are eligible. Each job contains the saved `statement_html`, its `statement_sha256`, the `source_sha256`, and its `update_url`. Submit a PATCH to that URL with both hashes, a `tags` array, and `difficulty` set to `easy`, `medium`, or `hard`. Use the same credentials as for transcription jobs.

The classification scan can return an empty batch with a `next_cursor`. Pass it as `after` to continue the scan. Classifying a saved statement removes it from this queue. Editing the HTML puts the new version back in the queue. Tags and difficulty appear on the problem page and in its statement API response.

## GitHub Actions deployment

[The workflow](.github/workflows/ci-cd.yml) tests pull requests and pushes to `main`. A passing push to `main` can deploy over SSH to the VPS. The release script checks that the tested revision is still the tip of `main`, restarts Gunicorn, and checks the local HTTP endpoint. The VPS [Nginx configuration](deploy/nginx-icpc.conf) proxies to `127.0.0.1:8000`. It rate-limits sign-in attempts. Flask requires sign-in for the catalog, downloads, and administration. Install proxy changes as root and run `nginx -t` before reloading Nginx.

### One-time VPS setup

Create the `icpc` service account and checkout on your Linux server. If the repository is private, authorize a separate read-only GitHub deploy key for the server before cloning.

```sh
sudo useradd --system --create-home --shell /bin/bash icpc
sudo install -d -o icpc -g icpc /srv/icpc
sudo -u icpc -H git clone git@github.com:Qwerty-Pi/vibe-icpc-archive.git /srv/icpc
sudo -u icpc -H python3 -m venv /srv/icpc/.venv
sudo -u icpc -H /srv/icpc/.venv/bin/python -m pip install -r /srv/icpc/requirements.txt gunicorn
sudo install -m 644 /srv/icpc/deploy/icpc.service /etc/systemd/system/icpc.service
sudo systemctl daemon-reload
sudo systemctl enable --now icpc.service
curl --fail http://127.0.0.1:8000/
```

Set the administrator credentials in `/etc/icpc/admin.env`, owned by root with mode `0600`, using the environment variable names above. Keep the signing secret stable across deploys. The systemd service enables secure cookies for HTTPS.

Systemd creates `/var/lib/icpc` for the database and PDFs. For an existing deployment, stop the old service and copy the contents of its complete data directory, including hidden files, into `/var/lib/icpc` before starting the new service. Give `icpc` ownership of the copied data. For a fresh deployment, place your contest PDFs under `/var/lib/icpc` or upload them through the site.

Authorize the Actions SSH public key in the `icpc` account's `~/.ssh/authorized_keys`. Use `visudo` to grant only the restart command used by the release script.

```sudoers
icpc ALL=(root) NOPASSWD: /usr/bin/systemctl restart icpc.service
```

### GitHub environment

In the repository settings, create an environment called `production` and restrict deployments to the `main` branch. Set these environment variables and secrets.

| Name | Kind | Value |
| --- | --- | --- |
| `DEPLOY_HOST` | Variable | VPS DNS name or IP address |
| `DEPLOY_USER` | Variable | `icpc` |
| `DEPLOY_SSH_KEY` | Secret | Private key for the Actions SSH connection |
| `DEPLOY_KNOWN_HOSTS` | Secret | VPS SSH host key entry, verified against the server |

The release script updates application files in place. If a deploy fails after changing the checkout, restore a known-good commit in `/srv/icpc`, reinstall its requirements in `.venv`, and restart `icpc.service`. Keep backups of `/var/lib/icpc` separately from the application checkout.

## Open contest PDFs

[The open-contest manifest](data/open-contests.json) records the original URLs and CC BY-SA 4.0 attribution for selected NWERC and SWERC problemsets. Place each unmodified PDF in the active data directory under `open/<id>.pdf`. The archive uses the manifest for the contest title, ID, year, and source links. The PDF files are kept in archive storage, separate from the application checkout.

## Discover contests and check coverage

`/admin/coverage` shows the live import log, the year-by-region PDF matrix, and the contest-level coverage table. Click a matrix cell for the contests behind its status. The importer uses the [ICPC Contest Archive catalogue](https://icpc-contest-archive.github.io/contests/) across all indexed tiers. It checks PDF signatures at published problemset URLs and looks for full-booklet PDF links on known statement pages. Verified public PDFs are linked at their source; PDFs with confirmed redistribution terms can be stored locally with attribution. A missing PDF means the checked sources yielded no verified booklet. The table retains evidence links and distinguishes documented, upcoming and unrecorded editions. Unconfirmed dates or places have a separate note.

Imported records use `ICPC <series name> <edition year>`; years follow the upstream edition numbering even when a contest took place in a different calendar year. The upstream continental championship tier is stored as `regional-finals` and displayed as **Regional Finals**, with geography in a separate field. A shared division view is recorded in coverage and with a backed up document can appear alongside its parent in the catalog.

Run from the checkout, with write access to the active data directory:

```sh
python tools/import_contests.py --data-dir data
python tools/import_contests.py --data-dir data --resume
```

The resume form retains verified links and searches the unresolved editions. The importer writes the catalogue and recent progress to hidden JSON files in the data directory, so code deploys and application restarts preserve them.

To preserve externally linked booklets locally, run `python tools/mirror_contests.py --data-dir data` after discovery. The script downloads each candidate to temporary storage, checks the PDF's opening pages for a booklet-wide CC BY or CC BY-SA notice, and publishes verified files with their source and attribution. Use `--contest <id>` to check a particular edition. The [publisher-license manifest](data/publisher-licenses.json) supplies exact source URLs for booklets whose organizers publish their license on the contest page. Use `--publisher-licenses` to run only those entries. PDFs without a verified redistribution notice keep their external links. The admin coverage page reports mirroring progress separately from URL discovery.

For a private copy, run `python tools/backup_contests.py --data-dir data` as the archive service user. It checks known public PDF URLs and compares the ICPC Archives edition listings at `https://icpcarchive.github.io/` for additional PDF links. The first page dimensions classify landscape PDFs as tutorials in `.private-tutorials/`; portrait PDFs are stored as statements in `.private-pdfs/`. Existing private files are reclassified on the next backup run. The signed-in catalog lists available statements and tutorials together by contest. The private backup log reports statement and tutorial counts. Failed downloads remain visible in the backup log totals, and rerunning skips existing copies. There is a per-file limit of 80 MB and a 3 GB free-space reserve for downloads.

To classify existing private files without checking the network, run `python tools/backup_contests.py --data-dir data --classify-existing-only`.

Audit saved PDFs against the catalog with `python tools/audit_contest_titles.py --data-dir data`.
The script emits JSON Lines with the catalog title, candidate headings from the first two pages or
PDF metadata, their locations, and possible name or year discrepancies. Use `--contest <id>` to
narrow the audit or `--all` to include records with no detected discrepancy. Scanned PDFs without a
text layer may need manual review. The script does not modify the archive.

To import additional editions from ICPC Archives, run
`python tools/import_missing_icpcarchives.py --data-dir data`. The command compares edition names and
years with the current catalog and merges ordered per-problem PDFs into complete booklets when every listed problem has a PDF. It records the edition page and PDF sources.

Refresh published contest names without changing contest IDs or downloading PDFs with
`python tools/refresh_contest_titles.py --data-dir data`.

`python tools/backfill_codeforces.py --data-dir data` checks Asia East editions without a statement
against the Codeforces Gym list and known contest sources. It saves available statement and editorial
PDFs separately and records matches, download results, and HTTP errors in `.codeforces-backfill.json`.
