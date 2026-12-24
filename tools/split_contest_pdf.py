"""Split a local contest problemset into one PDF per detected problem."""

import argparse
import sys
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PdfReadError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from problem_index import extract_problem, problem_index  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path, help="Contest problemset PDF")
    parser.add_argument("output_dir", type=Path, help="Directory for the individual problem PDFs")
    args = parser.parse_args()

    problems = problem_index(args.pdf)
    if not problems:
        parser.exit(1, f"No individual problem ranges found in {args.pdf}.\n")

    try:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        for label, _, _, _ in problems:
            output = args.output_dir / f"problem-{label}.pdf"
            if output.exists():
                raise FileExistsError(f"{output} already exists.")
        with args.pdf.open("rb") as stream:
            pdf = PdfReader(stream)
            for label, _, start, end in problems:
                statement = extract_problem(pdf, start, end)
                output = args.output_dir / f"problem-{label}.pdf"
                with output.open("xb") as destination:
                    destination.write(statement.getbuffer())
                print(output)
    except (OSError, ValueError, PdfReadError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
