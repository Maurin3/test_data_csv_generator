#!/usr/bin/env python3
"""Generate CSV files filled with test data, ready to be imported in an Odoo database.

Run without arguments to be prompted for everything, or describe the file on the command line:

    ./generator.py -o ~/partners.csv -n 100 -c "id=__import__.partner_%s" -c "name=Partner %s" \\
        -c "is_company={bool}" -c "country_id/id={choice:base.be|base.fr}"
"""

import argparse
import csv
import random
import re
import sys
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path


PATTERN_HELP = """\
Placeholders available in value patterns:
  %s                             line number (1, 2, 3...)
  {n:4}                          line number padded with zeros (0001, 0002...)
  {int:1..100}                   random integer
  {float:1..100}                 random number with 2 decimals
  {date:2026-01-01..2026-12-31}  random date
  {choice:a|b|c}                 random value from a list
  {bool}                         random True or False
"""

PLACEHOLDER = re.compile(r"%s|\{(n|int|float|date|choice|bool)(?::([^{}]*))?\}")

Generator = Callable[[int], str]


def parse_range(argument: str, convert: Callable) -> tuple:
    """Parse a `min..max` range."""
    low, separator, high = argument.partition("..")
    if not separator:
        raise ValueError(f"expected a range like 'min..max', got {argument!r}")
    low, high = convert(low.strip()), convert(high.strip())
    if low > high:
        raise ValueError(f"the range {argument!r} is reversed")
    return low, high


def compile_placeholder(kind: str | None, argument: str) -> Generator:
    """Return the function generating the value of one placeholder for a given line number."""
    if kind is None:  # %s
        return str
    if kind == "n":
        width = int(argument or 0)
        return lambda n: str(n).zfill(width)
    if kind == "int":
        low, high = parse_range(argument, int)
        return lambda n: str(random.randint(low, high))
    if kind == "float":
        low, high = parse_range(argument, float)
        return lambda n: f"{random.uniform(low, high):.2f}"
    if kind == "date":
        start, end = parse_range(argument, date.fromisoformat)
        days = (end - start).days
        return lambda n: (start + timedelta(days=random.randint(0, days))).isoformat()
    if kind == "choice":
        if not argument:
            raise ValueError("'choice' needs at least one value, like {choice:a|b}")
        choices = argument.split("|")
        return lambda n: random.choice(choices)
    return lambda n: random.choice(("True", "False"))


def compile_pattern(pattern: str) -> Generator:
    """Turn a value pattern into a function returning the value for a given line number."""
    parts: list[str | Generator] = []
    position = 0
    for match in PLACEHOLDER.finditer(pattern):
        parts.append(pattern[position : match.start()])
        parts.append(compile_placeholder(match[1], match[2] or ""))
        position = match.end()
    parts.append(pattern[position:])
    return lambda n: "".join(part if isinstance(part, str) else part(n) for part in parts)


def check_header(header: list[str]) -> None:
    if not all(header):
        raise ValueError("column names cannot be empty")
    if len(set(header)) != len(header):
        raise ValueError("each column can only be listed once")


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise ValueError("expected a number greater than 0")
    return number


def ask(question: str, convert: Callable = str, default: str = ""):
    """Ask a question until the answer is valid."""
    suffix = f" [{default}]" if default else ""
    while True:
        try:
            return convert(input(f"{question}{suffix}: ").strip() or default)
        except ValueError as error:
            print(f"  Invalid value: {error}")


def confirm(question: str, default: bool) -> bool:
    while True:
        answer = input(f"{question} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
        if not answer:
            return default
        if answer in ("y", "yes", "n", "no"):
            return answer in ("y", "yes")
        print("  Please answer 'y' or 'n'")


def parse_header(value: str) -> list[str]:
    header = [column.strip() for column in value.split(",")]
    check_header(header)
    return header


def parse_file_name(value: str) -> str:
    if not value:
        raise ValueError("the file name cannot be empty")
    return value.removesuffix(".csv")


def ask_everything() -> tuple[Path, dict[str, Generator], int]:
    print("Welcome to the test data CSV generator!\n")
    file_name = ask("File name", parse_file_name)
    directory = Path(ask("Directory", default=".")).expanduser()
    header = ask("Columns, as technical field names separated by ','", parse_header)

    columns: dict[str, Generator] = {}
    if "id" not in header and confirm(
        "Add an 'id' column with external IDs? Importing the file again will then update the records", True
    ):
        slug = re.sub(r"\W+", "_", file_name).lower()
        columns["id"] = compile_pattern(f"__import__.{slug}_%s")

    print(f"\n{PATTERN_HELP}")
    for name in header:
        columns[name] = ask(f"Value pattern for '{name}'", compile_pattern)

    return directory / f"{file_name}.csv", columns, ask("Number of lines", positive_int, "10")


def parse_column(value: str) -> tuple[str, Generator]:
    name, separator, pattern = value.partition("=")
    if not separator:
        raise argparse.ArgumentTypeError(f"expected 'field=pattern', got {value!r}")
    try:
        return name.strip(), compile_pattern(pattern)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"{name}: {error}") from error


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate a CSV file of test data to import in an Odoo database.",
        epilog=PATTERN_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("-o", "--output", type=Path, help="path of the CSV file to create")
    parser.add_argument("-n", "--lines", type=positive_int, default=10, help="number of lines (default: 10)")
    parser.add_argument(
        "-c", "--column", type=parse_column, action="append", metavar="FIELD=PATTERN", help="column to add, repeatable"
    )
    parser.add_argument("-f", "--force", action="store_true", help="overwrite the file if it exists")
    parser.add_argument("--seed", type=int, help="seed for the random values, to generate the same file again")
    arguments = parser.parse_args()

    if bool(arguments.output) != bool(arguments.column):
        parser.error("--output and --column must be used together")
    if arguments.column:
        try:
            check_header([name for name, _ in arguments.column])
        except ValueError as error:
            parser.error(str(error))
    return arguments


def write_csv(path: Path, columns: dict[str, Generator], nb_lines: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.writer(csv_file, quoting=csv.QUOTE_ALL)
        writer.writerow(columns)
        writer.writerows([generate(n) for generate in columns.values()] for n in range(1, nb_lines + 1))


def main() -> int:
    arguments = parse_arguments()
    if arguments.seed is not None:
        random.seed(arguments.seed)

    interactive = not arguments.column
    if interactive:
        path, columns, nb_lines = ask_everything()
    else:
        path, columns, nb_lines = arguments.output.expanduser(), dict(arguments.column), arguments.lines

    if path.exists() and not arguments.force:
        if not interactive:
            print(f"{path} already exists, use --force to overwrite it", file=sys.stderr)
            return 1
        if not confirm(f"{path} already exists, overwrite it?", False):
            print("Nothing was written.")
            return 1

    try:
        write_csv(path, columns, nb_lines)
    except OSError as error:
        print(f"Could not write the file: {error}", file=sys.stderr)
        return 1

    print(f"Your CSV file is ready: {path.resolve()} ({nb_lines} lines)")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.", file=sys.stderr)
        sys.exit(130)
