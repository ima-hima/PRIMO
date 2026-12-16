"""
Open an uploaded CSV as text, whichever way Excel saved it.

Excel on Windows saves "CSV UTF-8" as UTF-8 (with a byte-order mark) and plain
"CSV" in the Windows-1252 code page.  Try UTF-8 first: text in any other
encoding almost never happens to be valid UTF-8, so a successful decode is
reliable.  Otherwise it is Windows-1252.
"""

import io
from typing import TextIO


def read_csv_text(csv_path: str) -> str:
    with open(csv_path, "rb") as f:
        data = f.read()
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("cp1252")
    except UnicodeDecodeError as e:
        raise ValueError(
            f"Cannot read {csv_path}: it is neither UTF-8 nor Windows-1252 "
            f"(byte {e.start} is not valid)."
        ) from None


def open_csv(csv_path: str) -> TextIO:
    """Return the CSV's text, ready for csv.reader / csv.DictReader."""
    return io.StringIO(read_csv_text(csv_path), newline="")
