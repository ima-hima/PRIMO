"""
Script to build the session & scalar tables from the skull measurement file.

The input has one row per specimen, observer, group and original/cast:

    UNIQUEID, HYPOCODE, OBSERVER, SEXNO, GROUP_id, cast,
    <one column per variable, headed by the variable's id>, comments

Each row becomes a session, and each value in a variable column a measurement.
Sessions are numbered from 10324 and measurements from 200000, above the tooth
data's numbers. The upload replaces all skull data, so the numbers need not
match anything already in the database. SEXNO is not used; a specimen's sex is
kept with the specimen.

A value is a number, optionally followed by "e" (estimated). Anything else is
reported as an error.

Usage: create_skull_scalar.py --skull IN --sess OUT --scalar OUT
"""

import argparse
import csv
import re
import sys
from typing import TextIO

from csv_text import open_csv

PROTOCOL_ID = 4  # Skull - Caliper - Delson
FIRST_SESSION_ID = 10324
FIRST_SCALAR_ID = 200000
_VALUE = re.compile(r"(\d+(?:\.\d+)?|\.\d+)(?: ?e)?")
_MAX_VALUE_LENGTH = 10  # data_scalar.value

SESSION_COLUMNS = [
    "id",
    "observer_id",
    "group_id",
    "specimen_id",
    "original_id",
    "protocol_id",
    "comments",
    "filename",
    "hypocode",
]
SCALAR_COLUMNS = ["id", "session_id", "variable_id", "value"]


def process_skull(
    skull_path: str, session_out: TextIO, scalar_out: TextIO
) -> list[str]:
    """
    Read a skull CSV and write session and scalar CSVs.
    Returns a list of errors; the output is only usable when it is empty.
    """
    errors: list[str] = []
    sessions = csv.writer(session_out, lineterminator="\n")
    scalars = csv.writer(scalar_out, lineterminator="\n")
    sessions.writerow(SESSION_COLUMNS)
    scalars.writerow(SCALAR_COLUMNS)

    with open_csv(skull_path) as f:
        reader = csv.reader(f)
        header = [h.strip() for h in next(reader, [])]
        wanted = ["UNIQUEID", "HYPOCODE", "OBSERVER", "GROUP_id", "cast", "comments"]
        absent = [name for name in wanted if name not in header]
        if absent:
            return [f"The file is missing column(s): {', '.join(absent)}."]
        column = {name: header.index(name) for name in wanted}
        variables = [(i, name) for i, name in enumerate(header) if name.isdigit()]
        if not variables:
            return ["The file has no variable columns (headed by variable ids)."]

        session_id = FIRST_SESSION_ID
        scalar_id = FIRST_SCALAR_ID
        seen: dict[tuple[str, str, str, str], int] = {}
        for line, row in enumerate(reader, start=2):
            row = [cell.strip() for cell in row] + [""] * (len(header) - len(row))
            if not any(row):
                continue
            specimen = row[column["UNIQUEID"]]
            if not specimen.isdigit():
                errors.append(f"Row {line}: UNIQUEID '{specimen}' is not a number.")
                continue
            observer = row[column["OBSERVER"]]
            group = row[column["GROUP_id"]]
            original = row[column["cast"]]
            where = f"Row {line} (specimen {specimen})"
            for name, value in (
                ("OBSERVER", observer),
                ("GROUP_id", group),
                ("cast", original),
            ):
                if not value.isdigit():
                    errors.append(f"{where}: {name} '{value}' is not a number.")
            key = (specimen, observer, group, original)
            if key in seen:
                errors.append(
                    f"{where}: same specimen, observer, group and cast as row "
                    f"{seen[key]}."
                )
                continue
            seen[key] = line

            sessions.writerow(
                [
                    session_id,
                    observer,
                    group,
                    specimen,
                    original,
                    PROTOCOL_ID,
                    row[column["comments"]],
                    "skull",
                    row[column["HYPOCODE"]],
                ]
            )
            for i, variable_id in variables:
                value = " ".join(row[i].split())
                if not value:
                    continue
                if not _VALUE.fullmatch(value) or len(value) > _MAX_VALUE_LENGTH:
                    errors.append(
                        f"{where}: variable {variable_id} has the value '{value}', "
                        "which is not a measurement."
                    )
                    continue
                scalars.writerow([scalar_id, session_id, variable_id, value])
                scalar_id += 1
            session_id += 1
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Produce session and scalar csv files from a skull csv."
    )
    parser.add_argument("--skull", required=True, help="skull measurement CSV")
    parser.add_argument("--sess", required=True, help="session CSV to write")
    parser.add_argument("--scalar", required=True, help="scalar CSV to write")
    args = parser.parse_args()
    with open(args.sess, "w", newline="") as session_out, open(
        args.scalar, "w", newline=""
    ) as scalar_out:
        errors = process_skull(args.skull, session_out, scalar_out)
    for error in errors:
        print(error)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
