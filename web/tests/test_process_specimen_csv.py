import io
import sys
import tempfile
from csv import DictReader
from pathlib import Path

from django.test import SimpleTestCase

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent.parent / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from process_specimen_csv import process_specimens  # noqa: E402

_HEADER = (
    "id,hypocode,taxon_id,institute_id,catalog_number,mass,"
    "locality_id,sex_id,fossil_id,captive_id,type_id,comments"
)


def _make_csv(*rows: str) -> str:
    return _HEADER + "\n" + "\n".join(rows) + "\n"


def _blank_row(
    uid: str = "1001",
    hypo: str = "ABC001",
    taxon: str = "10",
    inst: str = "5",
    catnum: str = "CAT1",
    mass: str = "500",
    loc: str = "200",
    sex: str = "1",
    fossil: str = "E",
    captive: str = "W",
    typ: str = "H",
    comments: str = "",
) -> str:
    return (
        f"{uid},{hypo},{taxon},{inst},{catnum},{mass},{loc},{sex},"
        f"{fossil},{captive},{typ},{comments}"
    )


def _run(csv_content: str) -> tuple[list[dict], str]:
    with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
        f.write(csv_content)
        tmp = f.name
    out = io.StringIO()
    err = io.StringIO()
    process_specimens(tmp, out, err)
    out.seek(0)
    rows = list(DictReader(out))
    return rows, err.getvalue()


class ProcessSpecimenCsvTest(SimpleTestCase):
    def test_golden_path_all_output_fields(self) -> None:
        """
        Complete field check for a valid row with known inputs and expected outputs.
        """
        rows, errors = _run(
            _make_csv(
                _blank_row(
                    uid="42",
                    hypo="XYZ007",
                    taxon="15",
                    inst="3",
                    catnum="CAT99",
                    mass="750",
                    loc="300",
                    sex="2",
                    fossil="E",
                    captive="C",
                    typ="L",
                    comments="note",
                )
            )
        )
        self.assertEqual(errors, "")
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r["id"], "42")
        self.assertEqual(r["hypocode"], "XYZ007")
        self.assertEqual(r["taxon_id"], "15")
        self.assertEqual(r["institute_id"], "3")
        self.assertEqual(r["catalog_number"], "CAT99")
        self.assertEqual(r["mass"], "750")
        self.assertEqual(r["locality_id"], "300")
        self.assertEqual(r["sex_id"], "2")
        self.assertEqual(r["fossil_id"], "2")  # E → 2
        self.assertEqual(r["captive_id"], "1")  # C → 1
        self.assertEqual(r["taxonomic_type_id"], "2")  # L → 2
        self.assertEqual(r["comments"], "note")

    def test_valid_row_written(self) -> None:
        rows, errors = _run(_make_csv(_blank_row()))
        self.assertEqual(len(rows), 1)
        self.assertEqual(errors, "")

    def test_output_header_fields(self) -> None:
        rows, _ = _run(_make_csv(_blank_row()))
        self.assertEqual(
            set(rows[0].keys()),
            {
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
            },
        )

    def test_fossil_f_maps_to_1(self) -> None:
        rows, errors = _run(_make_csv(_blank_row(fossil="F")))
        self.assertEqual(rows[0]["fossil_id"], "1")
        self.assertEqual(errors, "")

    def test_fossil_e_maps_to_2(self) -> None:
        rows, errors = _run(_make_csv(_blank_row(fossil="E")))
        self.assertEqual(rows[0]["fossil_id"], "2")
        self.assertEqual(errors, "")

    def test_fossil_blank_maps_to_extant(self) -> None:
        rows, errors = _run(_make_csv(_blank_row(fossil="")))
        self.assertEqual(rows[0]["fossil_id"], "2")
        self.assertEqual(errors, "")

    def test_fossil_code_is_case_insensitive(self) -> None:
        for code, expected in [("f", "1"), ("e", "2")]:
            rows, errors = _run(_make_csv(_blank_row(fossil=code)))
            self.assertEqual(rows[0]["fossil_id"], expected, f"fossil={code}")
            self.assertEqual(errors, "")

    def test_fossil_invalid_writes_error(self) -> None:
        _, errors = _run(_make_csv(_blank_row(fossil="X")))
        self.assertIn("incorrect fossil type", errors)

    def test_fossil_with_blank_captive_is_wild_caught_fossil(self) -> None:
        rows, errors = _run(_make_csv(_blank_row(fossil="F", captive="")))
        self.assertEqual(rows[0]["captive_id"], "4")
        self.assertEqual(errors, "")

    def test_fossil_marked_wild_caught_stays_wild_caught(self) -> None:
        rows, errors = _run(_make_csv(_blank_row(fossil="F", captive="W")))
        self.assertEqual(rows[0]["captive_id"], "2")
        self.assertEqual(errors, "")

    def test_fossil_marked_captive_writes_error(self) -> None:
        for code in ["C", "P", "C?", "U"]:
            _, errors = _run(_make_csv(_blank_row(fossil="F", captive=code)))
            self.assertIn("is a fossil but has captive value", errors, code)

    def test_captive_letter_codes_mapped(self) -> None:
        for code, expected in [
            ("C", "1"),
            ("W", "2"),
            ("P", "3"),
            ("C?", "3"),
            ("U", "9"),
        ]:
            rows, errors = _run(_make_csv(_blank_row(captive=code)))
            self.assertEqual(rows[0]["captive_id"], expected, f"captive={code}")
            self.assertEqual(errors, "")

    def test_captive_blank_defaults_to_9(self) -> None:
        rows, errors = _run(_make_csv(_blank_row(captive="")))
        self.assertEqual(rows[0]["captive_id"], "9")
        self.assertEqual(errors, "")

    def test_captive_invalid_writes_error_and_defaults_to_9(self) -> None:
        rows, errors = _run(_make_csv(_blank_row(captive="Z")))
        self.assertEqual(rows[0]["captive_id"], "9")
        self.assertIn("incorrect captive value", errors)

    def test_taxonomic_type_letter_codes_mapped(self) -> None:
        for code, expected in [
            ("H", "1"),
            ("L", "2"),
            ("S", "3"),
            ("N", "4"),
            ("FN", "5"),
            ("FL", "6"),
            ("1", "1"),
            ("6", "6"),
        ]:
            rows, errors = _run(_make_csv(_blank_row(typ=code)))
            self.assertEqual(rows[0]["taxonomic_type_id"], expected, f"type={code}")
            self.assertEqual(errors, "")

    def test_taxonomic_type_blank_defaults_to_7(self) -> None:
        rows, _ = _run(_make_csv(_blank_row(typ="")))
        self.assertEqual(rows[0]["taxonomic_type_id"], "7")

    def test_taxonomic_type_invalid_writes_error_and_defaults_to_7(self) -> None:
        rows, errors = _run(_make_csv(_blank_row(typ="ZZZ")))
        self.assertEqual(rows[0]["taxonomic_type_id"], "7")
        self.assertIn("incorrect taxonomic type", errors)

    def test_mass_blank_defaults_to_0(self) -> None:
        rows, _ = _run(_make_csv(_blank_row(mass="")))
        self.assertEqual(rows[0]["mass"], "0")

    def test_locality_blank_defaults_to_10000(self) -> None:
        rows, _ = _run(_make_csv(_blank_row(loc="")))
        self.assertEqual(rows[0]["locality_id"], "10000")

    def test_sex_invalid_writes_error_but_row_still_written(self) -> None:
        rows, errors = _run(_make_csv(_blank_row(sex="X")))
        self.assertEqual(len(rows), 1)
        self.assertIn("incorrect sex", errors)

    def test_sex_blank_writes_error_but_row_still_written(self) -> None:
        rows, errors = _run(_make_csv(_blank_row(sex="")))
        self.assertEqual(len(rows), 1)
        self.assertIn("missing sex", errors)

    def test_duplicate_id_skipped_with_error(self) -> None:
        rows, errors = _run(
            _make_csv(
                _blank_row(uid="1001", hypo="ABC001"),
                _blank_row(uid="1001", hypo="ABC001"),
            )
        )
        self.assertEqual(len(rows), 1)
        self.assertIn("Repeated specimen id: 1001", errors)

    def test_duplicate_id_different_hypo_skipped_with_error(self) -> None:
        rows, errors = _run(
            _make_csv(
                _blank_row(uid="1001", hypo="ABC001"),
                _blank_row(uid="1001", hypo="XYZ999"),
            )
        )
        self.assertEqual(len(rows), 1)
        self.assertIn("Repeated specimen id: 1001", errors)

    def test_duplicate_id_reported_only_once(self) -> None:
        rows, errors = _run(
            _make_csv(
                _blank_row(uid="1001"),
                _blank_row(uid="1001"),
                _blank_row(uid="1001"),
            )
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(errors.count("1001"), 1)

    def test_no_duplicate_ids_no_error(self) -> None:
        rows, errors = _run(
            _make_csv(
                _blank_row(uid="1001"),
                _blank_row(uid="1002"),
                _blank_row(uid="1003"),
            )
        )
        self.assertEqual(len(rows), 3)
        self.assertEqual(errors, "")

    def test_multiple_valid_rows(self) -> None:
        rows, errors = _run(_make_csv(_blank_row(uid="1001"), _blank_row(uid="1002")))
        self.assertEqual(len(rows), 2)
        self.assertEqual(errors, "")

    def test_returns_count(self) -> None:
        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            f.write(_make_csv(_blank_row(uid="1001"), _blank_row(uid="1002")))
            tmp = f.name
        count = process_specimens(tmp, io.StringIO(), io.StringIO())
        self.assertEqual(count, 2)

    def test_comments_quotes_escaped(self) -> None:
        rows, _ = _run(_make_csv(_blank_row(comments='say "hello"')))
        self.assertIn('""hello""', rows[0]["comments"])

    def test_bom_stripped(self) -> None:
        with tempfile.NamedTemporaryFile(mode="wb", suffix=".csv", delete=False) as f:
            f.write(("﻿" + _make_csv(_blank_row())).encode("utf-8"))
            tmp = f.name
        out = io.StringIO()
        err = io.StringIO()
        process_specimens(tmp, out, err)
        out.seek(0)
        rows = list(DictReader(out))
        self.assertEqual(len(rows), 1)
        self.assertEqual(err.getvalue(), "")


class NonBreakingSpaceTest(SimpleTestCase):
    def test_non_breaking_spaces_become_ordinary_spaces(self) -> None:
        rows, errors = _run(
            _make_csv(
                _blank_row(
                    hypo="XBC\u00a0301", catnum="A\u00a0B", comments="two\u00a0words"
                )
            )
        )
        self.assertEqual(errors, "")
        self.assertEqual(rows[0]["hypocode"], "XBC 301")
        self.assertEqual(rows[0]["catalog_number"], "A B")
        self.assertEqual(rows[0]["comments"], "two words")

    def test_leading_zeros_in_catalog_number_are_kept(self) -> None:
        rows, _ = _run(_make_csv(_blank_row(catnum="0332652")))
        self.assertEqual(rows[0]["catalog_number"], "0332652")
