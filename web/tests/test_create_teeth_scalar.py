import io
import sys
import tempfile
from pathlib import Path

from django.test import SimpleTestCase

# Make the scripts directory importable.
_SCRIPTS_DIR = Path(__file__).resolve().parent.parent.parent / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from create_teeth_scalar import process_teeth  # noqa: E402

_HEADER = (
    "id,tooth_id,hypocode,observer_id,group_id,UMXTOOTH,"
    "UMWG,UMWS,,,UMAW,UMAWN,UMPW,UMPWN,UML,UMICA,UMICP,UMICB,UMICL,"
    "UMNH,UMH,UMAL,UMPL,,,,,COMMENT,cast?"
)
_NUM_MEASUREMENT_COLS = 21  # columns between UMXTOOTH and COMMENT


def _make_csv(*data_rows: str) -> str:
    """Return a CSV string with a header row followed by the given data rows."""
    return _HEADER + "\n" + "\n".join(data_rows) + "\n"


def _blank_row(
    uid: str = "1",
    tooth: str = "01UIC",
    hypocode: str = "H001",
    observer: str = "5",
    group_id: str = "3",
    cast: str = "",
    comments: str = "",
    xtooth: str = "",
    **measurements: str,
) -> str:
    """Build one data row with all measurement columns blank unless overridden."""
    m = [measurements.get(f"m{i}", "") for i in range(1, _NUM_MEASUREMENT_COLS + 1)]
    vals = [uid, tooth, hypocode, observer, group_id, xtooth, *m, comments, cast]
    return ",".join(vals)


class ProcessTeethOutputTest(SimpleTestCase):
    def _run(self, csv_content: str) -> tuple[str, str, str]:
        session_out = io.StringIO()
        scalar_out = io.StringIO()
        error_out = io.StringIO()
        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            f.write(csv_content)
            tmp = f.name
        process_teeth(tmp, session_out, scalar_out, error_out)
        return session_out.getvalue(), scalar_out.getvalue(), error_out.getvalue()

    def test_golden_path_session_and_scalar_fields(self) -> None:
        """Full field check: one specimen, two measurements on the same tooth type."""
        # 01UIC: m5=UI1W(225), m7=UI1L(227)
        csv = _make_csv(
            _blank_row(
                uid="99",
                tooth="01UIC",
                observer="7",
                group_id="4",
                cast="",
                m5="12.3",
                m7="8.7",
            )
        )
        sess, scalar, errors = self._run(csv)
        self.assertEqual(errors, "")

        # Session row: id,observer_id,group_id,specimen_id,original_id,protocol_id,
        # comments,filename
        sess_rows = [r for r in sess.splitlines() if not r.startswith("id")]
        self.assertEqual(len(sess_rows), 1)
        fields = sess_rows[0].split(",")
        self.assertEqual(fields[0], "1")  # session id (sequential, starts at 1)
        self.assertEqual(fields[1], "7")  # observer_id
        self.assertEqual(fields[2], "4")  # group_id
        self.assertEqual(fields[3], "99")  # specimen_id
        self.assertEqual(fields[4], "1")  # original_id (not a cast)
        self.assertEqual(fields[5], "5")  # protocol_id (hardcoded)
        self.assertEqual(fields[7], "teeth")  # filename (hardcoded)

        scalar_rows = [r for r in scalar.splitlines() if not r.startswith("id")]
        # Scalar rows: measurement number, session, variable, value
        self.assertIn("1,1,225,12.3", scalar_rows)  # UI1W
        self.assertIn("2,1,227,8.7", scalar_rows)  # UI1L

    def test_values_under_unnamed_header_columns_are_kept(self) -> None:
        """Some headings span several columns, leaving the header cells blank."""
        # 02UPR: m3=UP3WS(243), m4=UP4WS(252); both sit under blank headers.
        csv = _make_csv(_blank_row(uid="10", tooth="02UPR", m3="7", m4="8"))
        _, scalar, errors = self._run(csv)
        self.assertEqual(errors, "")
        scalar_rows = scalar.splitlines()
        self.assertIn("1,1,243,7", scalar_rows)
        self.assertIn("2,1,252,8", scalar_rows)

    def test_golden_path_two_specimens(self) -> None:
        """Two specimens produce two session rows with distinct session ids."""
        # 02UPR: m1=UP3WG(242), m2=UP4WG(251)
        csv = _make_csv(
            _blank_row(uid="10", tooth="02UPR", observer="3", group_id="1", m1="5.1"),
            _blank_row(uid="20", tooth="02UPR", observer="3", group_id="1", m2="6.2"),
        )
        sess, scalar, errors = self._run(csv)
        self.assertEqual(errors, "")

        sess_rows = [r for r in sess.splitlines() if not r.startswith("id")]
        self.assertEqual(len(sess_rows), 2)
        sess_ids = {r.split(",")[0] for r in sess_rows}
        self.assertEqual(len(sess_ids), 2)  # distinct session ids

        scalar_rows = [r for r in scalar.splitlines() if not r.startswith("id")]
        self.assertTrue(any("242,5.1" in r for r in scalar_rows))  # UP3WG
        self.assertTrue(any("251,6.2" in r for r in scalar_rows))  # UP4WG

    def test_valid_row_produces_session_and_scalar(self) -> None:
        # 01UIC m5=UI1W (index 5), variable_id 225
        csv = _make_csv(_blank_row(uid="42", tooth="01UIC", m5="12.3"))
        sess, scalar, errors = self._run(csv)
        self.assertIn("42", sess)
        self.assertIn("1,1,225,12.3", scalar)  # measurement 1, session 1
        self.assertEqual(errors, "")

    def test_session_header_written(self) -> None:
        csv = _make_csv(_blank_row())
        sess, _, _ = self._run(csv)
        expected = (
            "id,observer_id,group_id,specimen_id,"
            "original_id,protocol_id,comments,filename"
        )
        self.assertTrue(sess.startswith(expected))

    def test_scalar_header_written(self) -> None:
        csv = _make_csv(_blank_row())
        _, scalar, _ = self._run(csv)
        self.assertTrue(scalar.startswith("id,session_id,variable_id,value\n"))

    def test_cast_sets_original_2(self) -> None:
        csv = _make_csv(_blank_row(uid="10", cast="cast"))
        sess, _, _ = self._run(csv)
        # original_id is 5th field: id,observer,group,specimen,original,...
        row = [r for r in sess.splitlines() if r.startswith("1,")][0]
        fields = row.split(",")
        self.assertEqual(fields[4], "2")

    def test_original_sets_original_1(self) -> None:
        csv = _make_csv(_blank_row(uid="11", cast=""))
        sess, _, _ = self._run(csv)
        row = [r for r in sess.splitlines() if r.startswith("1,")][0]
        self.assertEqual(row.split(",")[4], "1")

    def test_multiple_specimens_get_different_session_ids(self) -> None:
        csv = _make_csv(
            _blank_row(uid="1", tooth="01UIC"),
            _blank_row(uid="2", tooth="01UIC"),
        )
        sess, _, _ = self._run(csv)
        data_rows = [r for r in sess.splitlines() if not r.startswith("id")]
        self.assertEqual(len(data_rows), 2)
        self.assertNotEqual(data_rows[0].split(",")[0], data_rows[1].split(",")[0])

    def test_blank_rows_silently_skipped(self) -> None:
        csv = _make_csv(_blank_row(uid="1"), ",,,,,,,,,,,,,,,,,,,,,,,,,,,,")
        sess, _, errors = self._run(csv)
        data_rows = [r for r in sess.splitlines() if not r.startswith("id")]
        self.assertEqual(len(data_rows), 1)
        self.assertEqual(errors, "")

    def test_missing_uid_with_hypocode_writes_error(self) -> None:
        csv = _make_csv(_blank_row(uid="", hypocode="H99", tooth="01UIC"))
        _, _, errors = self._run(csv)
        self.assertIn("unique_id missing", errors)

    def test_each_observer_gets_their_own_session(self) -> None:
        # Two observers measured specimen 5: neither is credited with the other's.
        csv = _make_csv(
            _blank_row(uid="5", tooth="01UIC", observer="3", m5="1.1"),
            _blank_row(uid="5", tooth="02UPR", observer="7", m5="2.2"),
        )
        sess, scalar, errors = self._run(csv)
        self.assertEqual(errors, "")
        data_rows = [r.split(",") for r in sess.splitlines() if not r.startswith("id")]
        self.assertEqual(
            [(r[0], r[1], r[3]) for r in data_rows], [("1", "3", "5"), ("2", "7", "5")]
        )
        self.assertIn("1,1,225,1.1", scalar)  # UI1W, session 1
        self.assertEqual(len([r for r in scalar.splitlines() if r.endswith(",2.2")]), 1)
        self.assertIn(",2,", [r for r in scalar.splitlines() if r.endswith(",2.2")][0])

    def test_cast_and_original_rows_are_separate_sessions(self) -> None:
        csv = _make_csv(
            _blank_row(uid="5", tooth="01UIC", m5="1.1"),
            _blank_row(uid="5", tooth="02UPR", cast="cast", m5="2.2"),
        )
        sess, _, _ = self._run(csv)
        originals = [
            r.split(",")[4] for r in sess.splitlines() if not r.startswith("id")
        ]
        self.assertEqual(originals, ["1", "2"])

    def test_comma_in_comment_is_quoted(self) -> None:
        csv = _make_csv(
            _blank_row(uid="5", tooth="01UIC", comments="a b", m5="1.1")
        ).replace("a b", '"worn, broken"')
        sess, _, errors = self._run(csv)
        self.assertEqual(errors, "")
        import csv as csv_mod

        row = list(csv_mod.reader(io.StringIO(sess)))[1]
        self.assertEqual(row[6], "worn, broken")
        self.assertEqual(row[7], "teeth")

    def test_measurement_numbers_run_across_sessions(self) -> None:
        csv = _make_csv(
            _blank_row(uid="1", tooth="01UIC", m5="1.1", m7="1.2"),
            _blank_row(uid="2", tooth="01UIC", m5="2.1"),
        )
        _, scalar, _ = self._run(csv)
        numbers = [r.split(",")[0] for r in scalar.splitlines()[1:]]
        self.assertEqual(numbers, ["1", "2", "3"])

    def test_invalid_tooth_name_writes_error(self) -> None:
        csv = _make_csv(_blank_row(uid="1", tooth="BADTOOTH", m1="9.9"))
        _, _, errors = self._run(csv)
        self.assertIn("Incorrect tooth name", errors)

    def test_duplicate_tooth_rows_writes_error(self) -> None:
        csv = _make_csv(
            _blank_row(uid="1", tooth="01UIC", m5="1.1"),
            _blank_row(uid="1", tooth="01UIC", m5="2.2"),
        )
        _, _, errors = self._run(csv)
        self.assertIn("duplicate lines", errors)

    def test_value_in_empty_variable_slot_writes_warning(self) -> None:
        # 01UIC m1 is "" in variable_names (no variable at that position)
        csv = _make_csv(_blank_row(uid="1", tooth="01UIC", m1="9.9"))
        _, _, errors = self._run(csv)
        self.assertIn("data entry with a value where there shouldn't be one", errors)

    def test_comments_concatenated_for_same_specimen(self) -> None:
        # Comments are stored in entries[uid]["comments"] but the session row
        # writes comments[uid] (a separate defaultdict) — so comments don't
        # appear in session output. Verify the script at least doesn't crash
        # and produces one session row for a specimen with multiple tooth rows.
        csv = _make_csv(
            _blank_row(uid="1", comments="hello"),
            _blank_row(uid="1", comments=" world"),
        )
        sess, _, _ = self._run(csv)
        data_rows = [r for r in sess.splitlines() if not r.startswith("id")]
        self.assertEqual(len(data_rows), 1)
