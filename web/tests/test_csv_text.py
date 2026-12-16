import csv
import sys
import tempfile
from pathlib import Path

from django.test import SimpleTestCase

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent.parent / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from csv_text import open_csv, read_csv_text  # noqa: E402

TEXT = "id,name\n1,Muséum d'Histoire\n2,Țării\n"


def _write(data: bytes) -> str:
    with tempfile.NamedTemporaryFile(mode="wb", suffix=".csv", delete=False) as f:
        f.write(data)
        return f.name


class ReadCsvTextTest(SimpleTestCase):
    def test_utf8_with_bom(self) -> None:
        self.assertEqual(read_csv_text(_write(("﻿" + TEXT).encode())), TEXT)

    def test_utf8_without_bom(self) -> None:
        self.assertEqual(read_csv_text(_write(TEXT.encode())), TEXT)

    def test_windows_1252(self) -> None:
        # Excel's plain "CSV" on Windows: é is a single byte (0xE9).
        text = "id,name\n1,Muséum d’Histoire\n"
        data = text.encode("cp1252")
        self.assertIn(b"\xe9", data)
        self.assertEqual(read_csv_text(_write(data)), text)

    def test_plain_ascii(self) -> None:
        self.assertEqual(read_csv_text(_write(b"id,name\n1,x\n")), "id,name\n1,x\n")

    def test_bytes_valid_in_neither_encoding_raise(self) -> None:
        # 0x81 is undefined in Windows-1252 and invalid as UTF-8.
        with self.assertRaises(ValueError):
            read_csv_text(_write(b"id,name\n1,\x81\n"))

    def test_open_csv_works_with_dictreader_and_embedded_newlines(self) -> None:
        path = _write(b'id,name\r\n1,"two\r\nlines"\r\n')
        with open_csv(path) as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(rows, [{"id": "1", "name": "two\r\nlines"}])
