"""
Script to build the scalar & session tables from Eric's tooth table
By: Katherine St. John
Date: July 2006

Modified April 2007 to include standard fields for the session table.

Edited and ported to Python by Eric Ford January 2023

Moved into PRIMO September 2026.

Session table: from the tooth table, grab the hyponum (column C)
and the observer (F), and make a list (without duplicates).
Then, print out the session table:

uniqueid,observer,specimen,5,1,y,,teeth,9

where observer and specimen are C and F from above,
the uniqueid is generated on the fly when printing out the table, and
the following values are hard-coded:
  protocol_id 5
  iteratio 1
  dfltsess y
  comments <empty>
  filename teeth
  createby 9

Scalar table: first generate a lookup table with the name of the
variables based on the type of tooth. For example,
if the tooth is 02UPR, then the J column holds the variable UP4WG,
if the tooth is 03UM1, then the J column holds the variable UM1WS.

Next, process each row from the file:
1. Find the type of tooth (column A).
2. Find the session's uniqueid (from column F & C, and session
   table above).
3. For each non-empty entry, find the variable's name (from type in
   column A and lookup table) to associate with the value.
4. Printing out for the scalar table: a running number (1, 2, 3...),
   the session's number, the variable's id and the value.

A session is one observer, in one group, measuring one specimen as an
original or as a cast. The upload replaces all tooth data and all session
ids are created anew, as the session table is just a cross table for measurements,
specimens, and observers.


Usage:

   teeth2scalar inputFile outSessionFile outScalarFile

where the inputFile is a CSV tooth Excel database and
the output files are CSV file to be read into the primo
database.
"""

import argparse
import csv
import os
from csv import DictReader
from pathlib import Path
from typing import Any, TextIO

import variables as v
from csv_text import open_csv


def process_teeth(
    teeth_path: str,
    session_out: TextIO,
    scalar_out: TextIO,
    error_out: TextIO,
    verbose: int = 0,
) -> None:
    """
    Read a teeth CSV and write session and scalar output CSVs.

    A session is one observer, in one group, measuring one specimen as an
    original or a cast. Sessions and measurements are numbered 1, 2, 3... in
    the order they appear; the upload replaces all tooth data, so the numbers
    only have to link measurements to their session.
    """
    entries: dict[tuple, dict[str, Any]] = {}
    duplicate_teeth: set = set()

    with open_csv(str(teeth_path)) as f:
        rows = DictReader(f, delimiter=",", quotechar='"')

        # Identify measurement columns: everything between group_id and COMMENT.
        # Some headings span several columns, leaving header cells blank. Name
        # those, or DictReader keeps only one value for all of them.
        fieldnames = [
            name or f"unnamed_{i}" for i, name in enumerate(rows.fieldnames or [])
        ]
        rows.fieldnames = fieldnames
        start = fieldnames.index("UMXTOOTH") + 1
        end = fieldnames.index("COMMENT")
        measurement_cols = fieldnames[start:end]

        for row in rows:
            if verbose > 3:
                print(f"line: {row}")
                print(f"\t {row['group_id']}, {row['hypocode']}")
            unique_id = row["id"]
            if not unique_id:
                if not row["hypocode"] and not row["tooth_id"]:
                    # Mostly Excel adding blank rows at the end.
                    continue
                error_out.write(f"unique_id missing: {row}\n")
            # Casts are 2 and originals are 1.
            original = 2 if row["cast?"] == "cast" else 1
            key = (unique_id, row["observer_id"], row["group_id"], original)
            if key not in entries:
                entries[key] = {
                    "session": len(entries) + 1,
                    "specimen": unique_id,
                    "observer": row["observer_id"],
                    "group_id": row["group_id"],
                    "original": original,
                    "hypocode": row["hypocode"],
                    "comments": "",
                    "values": {},
                }
            entry = entries[key]
            entry["hypocode"] = row["hypocode"]
            if row["COMMENT"]:
                entry["comments"] += row["COMMENT"]
            tooth_name = row["tooth_id"].strip()
            if tooth_name.endswith("X"):
                unknown_teeth(tooth_name, unique_id, row, entry, error_out)
            for num, col in enumerate(measurement_cols, start=1):
                cell = row.get(col, "")
                if cell:
                    try:
                        variable_name = v.variable_names[tooth_name][num]
                    except Exception as e:
                        error_out.write(
                            f"Incorrect tooth name? unique_id: {unique_id} "
                            f"hypocode: {row['hypocode']} tooth: {e}\n"
                        )
                        break
                    if variable_name:
                        if variable_name in entry["values"]:
                            duplicate_teeth.add(unique_id)
                        entry["values"][variable_name] = cell
                    else:
                        error_out.write(
                            "Warning: data entry with a value where "
                            "there shouldn't be one.\n"
                            f"    unique_id: {row['id']} hypocode: {row['hypocode']} "
                            f"tooth: {row['tooth_id']}"
                            f"    value: {cell}\n"
                        )
    if duplicate_teeth:
        count = len(duplicate_teeth)
        error_out.write(
            "Error: the following "
            f"{'tooth has' if count == 1 else f'{count} teeth have'} "
            "duplicate lines:\n"
        )
        for tooth in sorted(duplicate_teeth):
            error_out.write(f" {tooth}\n")

    sessions = csv.writer(session_out, lineterminator="\n")
    scalars = csv.writer(scalar_out, lineterminator="\n")
    sessions.writerow(
        [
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
    )
    scalars.writerow(["id", "session_id", "variable_id", "value"])
    scalar_id = 0
    for entry in entries.values():
        if verbose > 2:
            print(
                f"{entry['hypocode']} group {entry['group_id']} "
                f"has {len(entry['values'])} measurements and is "
                f"assigned the session {entry['session']}."
            )
        sessions.writerow(
            [
                entry["session"],
                entry["observer"],
                entry["group_id"],
                entry["specimen"],
                entry["original"],
                5,
                entry["comments"],
                "teeth",
                entry["hypocode"],
            ]
        )
        for variable_name, value in entry["values"].items():
            scalar_id += 1
            scalars.writerow(
                [scalar_id, entry["session"], v.variable_ids[variable_name], value]
            )


def unknown_teeth(
    tooth_name: str, unique_id: str, row: dict, entry: dict, error_out: TextIO
) -> None:
    """
    Deal with teeth whose position is unknown, but have good guesses.
    Errors with missing values are considered the same as "position
    uncertain," as are 0s, which we assume are mistyped.
    Other values we code as "position uncertain" but kick out an error.
    """
    if tooth_name.endswith("UMX"):
        try:
            entry["comments"] += f" {v.UMXTOOTH[row['UMXTOOTH']]}"
        except Exception as e:
            if str(e) != "''" and str(e) != "'0'":
                error_out.write(
                    f"Warning: UMXTOOTH with incorrect value, {e}, "
                    f"in XTOOTH column. unique id: {unique_id}. "
                    'A value of "upper molar position uncertain" was output.\n'
                )
            entry["comments"] += f" {v.UMXTOOTH['9']}"
    elif tooth_name.endswith("UPX"):
        try:
            entry["comments"] += f" {v.UPXTOOTH[row['UMXTOOTH']]}"
        except Exception as e:
            if str(e) != "''" and str(e) != "'0'":
                error_out.write(
                    f"Warning: UPXTOOTH with incorrect value, {e}, "
                    f"in XTOOTH column. unique id: {unique_id}. "
                    'A value of "upper premolar position uncertain" was output.\n'
                )
            entry["comments"] += f" {v.UPXTOOTH['9']}"
    elif tooth_name.endswith("LMX"):
        try:
            entry["comments"] += f" {v.LMXTOOTH[row['UMXTOOTH']]}"
        except Exception as e:
            if str(e) != "''" and str(e) != "'0'":
                error_out.write(
                    f"Warning: LMXTOOTH with incorrect value, {e}, "
                    f"in XTOOTH column. unique id: {unique_id}. "
                    'A value of "lower molar position uncertain" was output.\n'
                )
            entry["comments"] += f" {v.LMXTOOTH['9']}"


def main() -> None:
    data_path = Path("csvs")
    try:
        os.mkdir(data_path)
    except FileExistsError:
        pass
    with open(data_path / args["sess"], "w") as session_out, open(
        data_path / args["scalar"], "w"
    ) as scalar_out, open(data_path / "teeth_scalar_errors.txt", "w") as error_out:
        process_teeth(
            args["teeth"], session_out, scalar_out, error_out, args["verbose"]
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Produce session and scalar csv files from teeth csv."
    )
    parser.add_argument(
        "--teeth",
        metavar="teeth_input_file",
        type=str,
        help="the name of the input file",
        required=True,
    )
    parser.add_argument(
        "--sess",
        metavar="session_output_file",
        type=str,
        help="the name of the session output file",
        required=True,
    )
    parser.add_argument(
        "--scalar",
        metavar="scalar_output_file",
        type=str,
        help="the name of the scalar output file",
        required=True,
    )
    parser.add_argument(
        "--verbose",
        "-v",
        help="Repeat up to 3 v's. More v's -> more verbose output",
        action="count",
        default=0,
    )

    args = vars(parser.parse_args())
    main()
