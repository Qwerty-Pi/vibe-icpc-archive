"""Extract and store HTML transcriptions for a local contest PDF."""

import argparse
import os
import sys
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PdfReadError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from problem_html import html_path, save_html, source_digest, transcribe  # noqa: E402
from problem_index import problem_index  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path, help="Contest problemset PDF")
    parser.add_argument("--data-dir", type=Path, default=Path(os.environ.get("ICPC_DATA_DIR", "data")),
                        help="Archive data directory where HTML is stored")
    args = parser.parse_args()

    problems = problem_index(args.pdf)
    if not problems:
        parser.exit(1, f"No individual problem ranges found in {args.pdf}.\n")

    try:
        with args.pdf.open("rb") as stream:
            digest = source_digest(stream)
            pdf = PdfReader(stream)
            for label, _, start, end in problems:
                path = html_path(args.data_dir, digest, label)
                save_html(path, transcribe(pdf, start, end, label))
                print(path)
    except (OSError, ValueError, PdfReadError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
