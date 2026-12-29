"""
Process a specimen CSV and write a cleaned CSV ready for DB import.

Input CSV columns (case-sensitive):
  id, hypocode, taxon_id, institute_id, catalog_no, mass,
  location_id, sex_id, fossil_id, captive_id, type_id, comments

Output CSV columns (matching specimen table):
  id, hypocode, taxon_id, institute_id, catalog_number, mass,
  locality_id, sex_id, fossil_id, captive_id, taxonomic_type_id, comments

Usage:
  python process_specimen_csv.py --in specimen.csv --out specimen_import.csv
"""

import argparse
from csv import DictReader, DictWriter
from typing import TextIO

from csv_text import open_csv

_TYPE_LOOKUP = {
    "1": "1",
    "2": "2",
    "3": "3",
    "4": "4",
    "5": "5",
    "6": "6",
    "H": "1",
    "L": "2",
    "S": "3",
    "N": "4",
    "FN": "5",
    "FL": "6",
}
_CAPTIVE_LOOKUP = {"C": "1", "W": "2", "P": "3", "C?": "3", "U": "9"}
_WILD_CAUGHT_FOSSIL = "4"
_VALID_SEX = {"1", "2", "3", "4", "5", "6", "9"}
_OUT_FIELDS = [
    "id",
    "hypocode",
    "taxon_id",
    "institute_id",
    "catalog_number",
    "mass",
    "locality_id",
    "sex_id",
    "fossil_id",
    "captive_id",
    "taxonomic_type_id",
    "comments",
]


def process_specimens(in_path: str, out: TextIO, error_out: TextIO) -> int:
    """
    Read specimen CSV at in_path, write cleaned rows to out.
    Returns the number of specimens written.
    """
    seen_ids: set[str] = set()
    dup_ids: set[str] = set()
    writer = DictWriter(out, fieldnames=_OUT_FIELDS)
    writer.writeheader()
    count = 0

    with open_csv(in_path) as f:
        for raw in DictReader(f):
            # Non-breaking spaces (from Excel) become ordinary spaces.
            row = {k: v.replace("\xa0", " ").strip() for k, v in raw.items()}
            uid = row["id"]
            hypo = row["hypocode"]
            if uid in seen_ids:
                if uid not in dup_ids:
                    error_out.write(f"Repeated specimen id: {uid}\n")
                    dup_ids.add(uid)
                continue
            seen_ids.add(uid)

            # Anything not marked as a fossil is extant.
            fossil_code = row["fossil_id"].upper()
            if fossil_code not in ("F", "E", ""):
                error_out.write(
                    f"Specimen {uid} has incorrect fossil type: {row['fossil_id']}\n"
                )
            fossil = "1" if fossil_code == "F" else "2"

            sex = row["sex_id"]
            if sex not in _VALID_SEX:
                if sex == "":
                    error_out.write(f"Specimen {uid} missing sex\n")
                else:
                    error_out.write(f"Specimen {uid} has incorrect sex: {sex}\n")

            mass = row["mass"] or "0"

            taxonomic_type = row["type_id"].upper()
            if taxonomic_type and taxonomic_type not in _TYPE_LOOKUP:
                error_out.write(
                    f"Specimen {uid} has incorrect taxonomic type: "
                    f"{taxonomic_type}\n"
                )
                taxonomic_type = ""
            elif taxonomic_type:
                taxonomic_type = _TYPE_LOOKUP[taxonomic_type]

            locality_id = row["locality_id"] or "10000"

            captive_code = row["captive_id"].upper()
            if captive_code and captive_code not in _CAPTIVE_LOOKUP:
                error_out.write(
                    f"Specimen {uid} has incorrect captive value: {captive_code}\n"
                )
                captive = "9"
            elif fossil_code == "F":
                # A fossil can't have been captive. If the file doesn't say
                # it was wild-caught, it's "wild-caught/fossil".
                if captive_code not in ("W", ""):
                    error_out.write(
                        f"Specimen {uid} is a fossil but has captive value: "
                        f"{captive_code}\n"
                    )
                captive = "2" if captive_code == "W" else _WILD_CAUGHT_FOSSIL
            else:
                captive = _CAPTIVE_LOOKUP.get(captive_code, "9")

            comments = row["comments"].replace('"', '""')

            writer.writerow(
                {
                    "id": uid,
                    "hypocode": hypo,
                    "taxon_id": row["taxon_id"],
                    "institute_id": row["institute_id"],
                    "catalog_number": row["catalog_number"],
                    "mass": mass,
                    "locality_id": locality_id,
                    "sex_id": sex,
                    "fossil_id": fossil,
                    "captive_id": captive,
                    "taxonomic_type_id": taxonomic_type or "7",
                    "comments": comments,
                }
            )
            count += 1

    return count


def main() -> None:
    parser = argparse.ArgumentParser(description="Clean a specimen CSV for DB import.")
    parser.add_argument("--in", dest="infile", required=True, help="input specimen CSV")
    parser.add_argument(
        "--out", dest="outfile", required=True, help="output specimen CSV"
    )
    args = parser.parse_args()

    import sys

    with open(args.outfile, "w", newline="") as out:
        count = process_specimens(args.infile, out, sys.stderr)
    print(f"{count} specimens written to {args.outfile}")


if __name__ == "__main__":
    main()
