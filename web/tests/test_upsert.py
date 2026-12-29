import os
import tempfile
from contextlib import contextmanager
from decimal import Decimal
from typing import Generator

from django.db import connection
from django.test import SimpleTestCase, TestCase

from web.views import (  # type: ignore[attr-defined]
    _find_missing_specimens,
    _format_db_error,
    _preview_country_counts,
    _preview_locality_counts,
    _preview_specimen_counts,
    _preview_teeth_counts,
    _upsert_country_data,
    _upsert_specimen_data,
    _upsert_teeth_data,
)

SESSION_HEADER = (
    "id,observer_id,group_id,specimen_id,original_id,protocol_id,comments,filename\n"
)
SCALAR_HEADER = "id,session_id,variable_id,value\n"


def _sess_csv(*rows: str) -> str:
    return SESSION_HEADER + "\n".join(rows) + "\n"


def _scalar_csv(*rows: str) -> str:
    return SCALAR_HEADER + "\n".join(rows) + "\n"


class UpsertTeethDataTest(TestCase):
    def setUp(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=0")
            c.execute(
                "INSERT IGNORE INTO specimen (id, taxonomic_type_id, updated_at)"
                " VALUES (100, 1, NOW()),"
                "        (101, 1, NOW())"
            )

    def tearDown(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=1")

    def _run(
        self, sess_content: str, scalar_content: str
    ) -> tuple[list[str], dict[str, int]]:
        with (
            tempfile.NamedTemporaryFile(
                mode="w", suffix=".sess.csv", delete=False
            ) as sf,
            tempfile.NamedTemporaryFile(
                mode="w", suffix=".scalar.csv", delete=False
            ) as scf,
        ):
            sf.write(sess_content)
            scf.write(scalar_content)
            sess_path = sf.name
            scalar_path = scf.name
        return _upsert_teeth_data(sess_path, scalar_path, set())

    def _session_row(self, id: int) -> dict | None:
        with connection.cursor() as c:
            c.execute("SELECT * FROM session WHERE id=%s", [id])
            cols = [d[0] for d in c.description]
            row = c.fetchone()
            return dict(zip(cols, row)) if row else None

    def _scalar_rows(self, session_id: int) -> list[dict]:
        with connection.cursor() as c:
            c.execute(
                "SELECT * FROM data_scalar WHERE session_id=%s ORDER BY id",
                [session_id],
            )
            cols = [d[0] for d in c.description]
            return [dict(zip(cols, r)) for r in c.fetchall()]

    def test_inserts_new_session_and_scalar(self) -> None:
        errors, counts = self._run(
            _sess_csv("1,9,2,100,1,5,test comment,teeth"),
            _scalar_csv("100,1,225,12.3"),
        )
        self.assertEqual(errors, [])
        self.assertEqual(counts["sessions_inserted"], 1)
        self.assertEqual(counts["scalars_inserted"], 1)
        sess = self._session_row(1)
        self.assertIsNotNone(sess)
        assert sess is not None
        self.assertEqual(sess["specimen_id"], 100)
        self.assertEqual(sess["comments"], "test comment")
        scalars = self._scalar_rows(1)
        self.assertEqual(len(scalars), 1)
        self.assertEqual(scalars[0]["value"], "12.3")

    def test_updates_existing_session_on_duplicate(self) -> None:
        self._run(
            _sess_csv("1,9,2,100,1,5,original comment,teeth"),
            _scalar_csv("100,1,225,12.3"),
        )
        errors, counts = self._run(
            _sess_csv("1,9,2,100,1,5,updated comment,teeth"),
            _scalar_csv("100,1,225,9.9"),
        )
        self.assertEqual(errors, [])
        self.assertEqual(counts["sessions_updated"], 1)
        self.assertEqual(counts["scalars_updated"], 1)
        sess = self._session_row(1)
        assert sess is not None
        self.assertEqual(sess["comments"], "updated comment")
        scalars = self._scalar_rows(1)
        self.assertEqual(scalars[0]["value"], "9.9")

    def test_inserts_multiple_sessions_and_scalars(self) -> None:
        errors, counts = self._run(
            _sess_csv(
                "1,9,2,100,1,5,,teeth",
                "2,9,2,101,1,5,,teeth",
            ),
            _scalar_csv(
                "100,1,225,1.1",
                "101,2,225,2.2",
            ),
        )
        self.assertEqual(errors, [])
        self.assertEqual(counts["sessions_inserted"], 2)
        self.assertEqual(counts["scalars_inserted"], 2)
        self.assertIsNotNone(self._session_row(1))
        self.assertIsNotNone(self._session_row(2))
        self.assertEqual(len(self._scalar_rows(1)), 1)
        self.assertEqual(len(self._scalar_rows(2)), 1)

    def test_bad_session_row_logged_and_continues(self) -> None:
        # variable_id 999999 doesn't exist but FK checks are off;
        # use an invalid specimen_id type to force an error instead
        # by passing a non-numeric value
        errors, _ = self._run(
            _sess_csv("BADID,9,2,100,1,5,,teeth"),
            _scalar_csv("100,1,225,1.0"),
        )
        self.assertTrue(len(errors) > 0)
        self.assertIn("Failed to insert session", errors[0])
        # scalar still inserted despite session error
        with connection.cursor() as c:
            c.execute("SELECT COUNT(*) FROM data_scalar WHERE session_id=1")
            self.assertEqual(c.fetchone()[0], 1)

    def test_empty_csvs_produce_no_errors(self) -> None:
        errors, counts = self._run(SESSION_HEADER, SCALAR_HEADER)
        self.assertEqual(errors, [])
        self.assertEqual(counts["sessions_inserted"], 0)
        self.assertEqual(counts["scalars_inserted"], 0)

    def test_skipped_session_ids_excluded(self) -> None:
        # Session 1 is in the skipped set; its scalar should also be skipped.
        errors, counts = self._run(
            _sess_csv("1,9,2,100,1,5,,teeth", "2,9,2,101,1,5,,teeth"),
            _scalar_csv("10,1,225,1.1", "11,2,225,2.2"),
        )
        # Re-run with session 1 in skipped set
        with (
            tempfile.NamedTemporaryFile(
                mode="w", suffix=".sess.csv", delete=False
            ) as sf,
            tempfile.NamedTemporaryFile(
                mode="w", suffix=".scalar.csv", delete=False
            ) as scf,
        ):
            sf.write(_sess_csv("1,9,2,100,1,5,,teeth", "2,9,2,101,1,5,,teeth"))
            scf.write(_scalar_csv("10,1,225,1.1", "11,2,225,2.2"))
            sess_path = sf.name
            scalar_path = scf.name
        with connection.cursor() as c:
            c.execute("DELETE FROM data_scalar")
            c.execute("DELETE FROM session")
        errors2, counts2 = _upsert_teeth_data(sess_path, scalar_path, {"1"})
        self.assertEqual(errors2, [])
        self.assertEqual(counts2["sessions_inserted"], 1)
        self.assertEqual(counts2["scalars_inserted"], 1)
        with connection.cursor() as c:
            c.execute("SELECT id FROM session")
            ids = [r[0] for r in c.fetchall()]
        self.assertNotIn(1, ids)
        self.assertIn(2, ids)


SPECIMEN_HEADER = (
    "id,hypocode,taxon_id,institute_id,catalog_number,"
    "mass,locality_id,sex_id,fossil_id,captive_id,taxonomic_type_id,comments\n"
)


def _spec_csv(*rows: str) -> str:
    return SPECIMEN_HEADER + "\n".join(rows) + "\n"


def _spec_row(
    id: str = "200",
    hypo: str = "XYZ001",
    taxon: str = "1",
    inst: str = "1",
    catnum: str = "C1",
    mass: str = "500",
    loc: str = "1",
    sex: str = "1",
    fossil: str = "2",
    captive: str = "2",
    typ: str = "1",
    comments: str = "",
) -> str:
    return (
        f"{id},{hypo},{taxon},{inst},{catnum},{mass},"
        f"{loc},{sex},{fossil},{captive},{typ},{comments}"
    )


@contextmanager
def _fk_off() -> Generator[None, None, None]:
    with connection.cursor() as c:
        c.execute("SET FOREIGN_KEY_CHECKS=0")
    try:
        yield
    finally:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=1")


class PreviewTeethCountsTest(TestCase):
    def setUp(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=0")
            c.execute(
                "INSERT IGNORE INTO specimen (id, taxonomic_type_id, updated_at)"
                " VALUES (100, 1, NOW()), (101, 1, NOW())"
            )

    def tearDown(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=1")

    def _make_csvs(self, sess_content: str, scalar_content: str) -> tuple[str, str]:
        sf = tempfile.NamedTemporaryFile(mode="w", suffix=".sess.csv", delete=False)
        scf = tempfile.NamedTemporaryFile(mode="w", suffix=".scalar.csv", delete=False)
        sf.write(sess_content)
        scf.write(scalar_content)
        sf.close()
        scf.close()
        return sf.name, scf.name

    def test_all_new_counted_as_inserts(self) -> None:
        sess_path, scalar_path = self._make_csvs(
            _sess_csv("1,9,2,100,1,5,,teeth"),
            _scalar_csv("10,1,225,1.1"),
        )
        counts, missing, skipped = _preview_teeth_counts(sess_path, scalar_path)
        self.assertEqual(counts["sessions_insert"], 1)
        self.assertEqual(counts["sessions_update"], 0)
        self.assertEqual(counts["scalars_insert"], 1)
        self.assertEqual(counts["scalars_update"], 0)
        self.assertEqual(missing, [])

    def test_existing_rows_counted_as_updates(self) -> None:
        # Insert with old comment and value; CSV has different values.
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=0")
            c.execute(
                "INSERT INTO session (id, observer_id, group_id, specimen_id,"
                " original_id, protocol_id, comments, filename, updated_at)"
                " VALUES (1, 9, 2, 100, 1, 5, 'old comment', 'teeth', NOW())"
            )
            c.execute(
                "INSERT INTO data_scalar (id, session_id, variable_id,"
                " value, updated_at)"
                " VALUES (10, 1, 225, '1.1', NOW())"
            )
        sess_path, scalar_path = self._make_csvs(
            _sess_csv("1,9,2,100,1,5,new comment,teeth"),
            _scalar_csv("10,1,225,9.9"),
        )
        counts, missing, skipped = _preview_teeth_counts(sess_path, scalar_path)
        self.assertEqual(counts["sessions_insert"], 0)
        self.assertEqual(counts["sessions_update"], 1)
        self.assertEqual(counts["scalars_insert"], 0)
        self.assertEqual(counts["scalars_update"], 1)

    def test_missing_specimen_reported_and_session_skipped(self) -> None:
        sess_path, scalar_path = self._make_csvs(
            _sess_csv("1,9,2,99999,1,5,,teeth"),  # specimen 99999 not in DB
            _scalar_csv("10,1,225,1.1"),
        )
        counts, missing, skipped = _preview_teeth_counts(sess_path, scalar_path)
        self.assertIn("99999", missing)
        self.assertIn("1", skipped)
        self.assertEqual(counts["sessions_insert"], 0)
        self.assertEqual(counts["scalars_insert"], 0)

    def test_empty_csvs_all_zeros(self) -> None:
        sess_path, scalar_path = self._make_csvs(SESSION_HEADER, SCALAR_HEADER)
        counts, missing, skipped = _preview_teeth_counts(sess_path, scalar_path)
        self.assertEqual(
            counts,
            {
                "sessions_insert": 0,
                "sessions_update": 0,
                "scalars_insert": 0,
                "scalars_update": 0,
            },
        )
        self.assertEqual(missing, [])

    def test_mixed_insert_and_update(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=0")
            c.execute(
                "INSERT INTO session (id, observer_id, group_id, specimen_id,"
                " original_id, protocol_id, comments, filename, updated_at)"
                " VALUES (1, 9, 2, 100, 1, 5, 'old comment', 'teeth', NOW())"
            )
        # CSV has a changed comment for session 1 and a new session 2
        sess_path, scalar_path = self._make_csvs(
            _sess_csv("1,9,2,100,1,5,new comment,teeth", "2,9,2,101,1,5,,teeth"),
            _scalar_csv("10,1,225,1.1", "11,2,225,2.2"),
        )
        counts, missing, _ = _preview_teeth_counts(sess_path, scalar_path)
        self.assertEqual(counts["sessions_insert"], 1)
        self.assertEqual(counts["sessions_update"], 1)


class FindMissingSpecimensTest(TestCase):
    def setUp(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=0")
            c.execute(
                "INSERT IGNORE INTO specimen (id, taxonomic_type_id, updated_at)"
                " VALUES (100, 1, NOW())"
            )

    def tearDown(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=1")

    def test_no_missing_when_all_present(self) -> None:
        rows = [{"id": "1", "specimen_id": "100"}]
        with connection.cursor() as cursor:
            missing, skipped = _find_missing_specimens(cursor, rows)
        self.assertEqual(missing, [])
        self.assertEqual(skipped, set())

    def test_missing_specimen_identified(self) -> None:
        rows = [{"id": "1", "specimen_id": "99999"}]
        with connection.cursor() as cursor:
            missing, skipped = _find_missing_specimens(cursor, rows)
        self.assertIn("99999", missing)
        self.assertIn("1", skipped)

    def test_empty_rows(self) -> None:
        with connection.cursor() as cursor:
            missing, skipped = _find_missing_specimens(cursor, [])
        self.assertEqual(missing, [])
        self.assertEqual(skipped, set())

    def test_partial_missing(self) -> None:
        rows = [
            {"id": "1", "specimen_id": "100"},
            {"id": "2", "specimen_id": "99999"},
        ]
        with connection.cursor() as cursor:
            missing, skipped = _find_missing_specimens(cursor, rows)
        self.assertEqual(missing, ["99999"])
        self.assertEqual(skipped, {"2"})


class UpsertSpecimenDataTest(TestCase):
    def setUp(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=0")

    def tearDown(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=1")

    def _run(self, content: str) -> tuple[list[str], dict[str, int]]:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".specimen.csv", delete=False
        ) as f:
            f.write(content)
            path = f.name
        return _upsert_specimen_data(path)

    def test_inserts_new_specimen(self) -> None:
        errors, counts = self._run(_spec_csv(_spec_row(id="200")))
        self.assertEqual(errors, [])
        self.assertEqual(counts["specimens_inserted"], 1)
        self.assertEqual(counts["specimens_updated"], 0)

    def test_updates_existing_specimen(self) -> None:
        self._run(_spec_csv(_spec_row(id="200", mass="100")))
        errors, counts = self._run(_spec_csv(_spec_row(id="200", mass="200")))
        self.assertEqual(errors, [])
        self.assertEqual(counts["specimens_inserted"], 0)
        self.assertEqual(counts["specimens_updated"], 1)
        with connection.cursor() as c:
            c.execute("SELECT mass FROM specimen WHERE id=200")
            self.assertEqual(c.fetchone()[0], Decimal("200"))

    def test_mass_keeps_its_decimals(self) -> None:
        self._run(_spec_csv(_spec_row(id="200", mass="8164.62")))
        self._run(_spec_csv(_spec_row(id="201", hypo="XYZ002", mass="17690.28395")))
        with connection.cursor() as c:
            c.execute("SELECT mass FROM specimen WHERE id IN (200, 201) ORDER BY id")
            self.assertEqual(
                [r[0] for r in c.fetchall()],
                [Decimal("8164.62"), Decimal("17690.28395")],
            )

    def test_reuploading_the_same_decimal_mass_is_not_an_update(self) -> None:
        content = _spec_csv(_spec_row(id="200", mass="8164.62"))
        path = tempfile.NamedTemporaryFile(
            mode="w", suffix=".specimen.csv", delete=False
        )
        path.write(content)
        path.close()
        _upsert_specimen_data(path.name)
        self.assertEqual(_preview_specimen_counts(path.name)["specimens_update"], 0)
        _, counts = _upsert_specimen_data(path.name)
        self.assertEqual(counts["specimens_updated"], 0)

    def test_query_output_trims_trailing_zeros_from_mass(self) -> None:
        with connection.cursor() as c:
            for stored, shown in (
                ("500", "500"),
                ("8164.62", "8164.62"),
                ("90700", "90700"),
                ("0", "0"),
                ("17690.28395", "17690.28395"),
            ):
                c.execute(
                    "SELECT TRIM(TRAILING '.' FROM TRIM(TRAILING '0' FROM "
                    "CAST(%s AS DECIMAL(14,5))))",
                    [stored],
                )
                self.assertEqual(c.fetchone()[0], shown)

    def test_inserts_multiple(self) -> None:
        errors, counts = self._run(
            _spec_csv(_spec_row(id="200"), _spec_row(id="201", hypo="XYZ002"))
        )
        self.assertEqual(errors, [])
        self.assertEqual(counts["specimens_inserted"], 2)

    def test_empty_csv_produces_no_errors(self) -> None:
        errors, counts = self._run(SPECIMEN_HEADER)
        self.assertEqual(errors, [])
        self.assertEqual(counts["specimens_inserted"], 0)
        self.assertEqual(counts["specimens_updated"], 0)


class PreviewSpecimenCountsTest(TestCase):
    def setUp(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=0")

    def tearDown(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=1")

    def _make_csv(self, content: str) -> str:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".specimen.csv", delete=False
        ) as f:
            f.write(content)
            return f.name

    def test_all_new_counted_as_inserts(self) -> None:
        path = self._make_csv(_spec_csv(_spec_row(id="300")))
        counts = _preview_specimen_counts(path)
        self.assertEqual(counts["specimens_insert"], 1)
        self.assertEqual(counts["specimens_update"], 0)

    def test_existing_counted_as_update(self) -> None:
        with connection.cursor() as c:
            c.execute(
                "INSERT IGNORE INTO specimen (id, taxonomic_type_id, updated_at)"
                " VALUES (300, 1, NOW())"
            )
        path = self._make_csv(_spec_csv(_spec_row(id="300")))
        counts = _preview_specimen_counts(path)
        self.assertEqual(counts["specimens_insert"], 0)
        self.assertEqual(counts["specimens_update"], 1)

    def test_mixed_insert_and_update(self) -> None:
        with connection.cursor() as c:
            c.execute(
                "INSERT IGNORE INTO specimen (id, taxonomic_type_id, updated_at)"
                " VALUES (300, 1, NOW())"
            )
        path = self._make_csv(
            _spec_csv(_spec_row(id="300"), _spec_row(id="301", hypo="XYZ002"))
        )
        counts = _preview_specimen_counts(path)
        self.assertEqual(counts["specimens_insert"], 1)
        self.assertEqual(counts["specimens_update"], 1)

    def test_empty_csv_all_zeros(self) -> None:
        path = self._make_csv(SPECIMEN_HEADER)
        counts = _preview_specimen_counts(path)
        self.assertEqual(counts, {"specimens_insert": 0, "specimens_update": 0})


class PreviewMatchesUpsertSpecimenTest(TestCase):
    """Preview counts must match the counts returned by the actual upsert."""

    def setUp(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=0")

    def tearDown(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=1")

    def _csv_path(self, content: str) -> str:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".specimen.csv", delete=False
        ) as f:
            f.write(content)
            return f.name

    def test_insert_preview_matches_upsert(self) -> None:
        csv = _spec_csv(_spec_row(id="400"), _spec_row(id="401", hypo="XYZ002"))
        path = self._csv_path(csv)
        preview = _preview_specimen_counts(path)
        _, counts = _upsert_specimen_data(path)
        self.assertEqual(preview["specimens_insert"], counts["specimens_inserted"])
        self.assertEqual(preview["specimens_update"], counts["specimens_updated"])

    def test_update_preview_matches_upsert(self) -> None:
        # Seed with old comment, then re-upload with a different comment.
        _upsert_specimen_data(
            self._csv_path(_spec_csv(_spec_row(id="400", comments="old")))
        )
        csv = _spec_csv(_spec_row(id="400", comments="new"))
        path = self._csv_path(csv)
        preview = _preview_specimen_counts(path)
        _, counts = _upsert_specimen_data(path)
        self.assertEqual(preview["specimens_insert"], counts["specimens_inserted"])
        self.assertEqual(preview["specimens_update"], counts["specimens_updated"])
        self.assertEqual(counts["specimens_updated"], 1)

    def test_noop_row_counts_as_neither_insert_nor_update(self) -> None:
        # Upload once to insert, then upload the same data again.
        csv = _spec_csv(_spec_row(id="400"))
        path = self._csv_path(csv)
        _upsert_specimen_data(path)
        # Second upload: nothing changed, should be 0 inserts and 0 updates.
        preview = _preview_specimen_counts(path)
        _, counts = _upsert_specimen_data(path)
        self.assertEqual(preview["specimens_insert"], 0)
        self.assertEqual(preview["specimens_update"], 0)
        self.assertEqual(counts["specimens_inserted"], 0)
        self.assertEqual(counts["specimens_updated"], 0)

    def test_mixed_preview_matches_upsert(self) -> None:
        # Seed 400 with old comment; 401 is new.
        _upsert_specimen_data(
            self._csv_path(_spec_csv(_spec_row(id="400", comments="old")))
        )
        csv = _spec_csv(
            _spec_row(id="400", comments="new"),
            _spec_row(id="401", hypo="XYZ002"),
        )
        path = self._csv_path(csv)
        preview = _preview_specimen_counts(path)
        _, counts = _upsert_specimen_data(path)
        self.assertEqual(preview["specimens_insert"], counts["specimens_inserted"])
        self.assertEqual(preview["specimens_update"], counts["specimens_updated"])
        self.assertEqual(counts["specimens_inserted"], 1)
        self.assertEqual(counts["specimens_updated"], 1)


class UpsertSpecimenRollbackTest(TestCase):
    """If any row fails, nothing from the file is saved."""

    def setUp(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=0")

    def tearDown(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=1")

    def _run(self, content: str) -> tuple[list[str], dict[str, int]]:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".specimen.csv", delete=False
        ) as f:
            f.write(content)
        return _upsert_specimen_data(f.name)

    def _comments(self, specimen_id: int) -> str | None:
        with connection.cursor() as c:
            c.execute("SELECT comments FROM specimen WHERE id=%s", [specimen_id])
            row = c.fetchone()
        return row[0] if row else None

    def test_a_failed_row_rolls_back_the_whole_file(self) -> None:
        self._run(_spec_csv(_spec_row(id="200", comments="before")))
        # Row id="BADID" causes a DB error (non-numeric key).
        csv = _spec_csv(
            _spec_row(id="200", comments="changed"),
            _spec_row(id="BADID"),
            _spec_row(id="202", comments="new"),
        )
        errors, counts = self._run(csv)
        self.assertEqual(len(errors), 1)
        self.assertIn("BADID", errors[0])
        self.assertEqual(counts, {"specimens_inserted": 0, "specimens_updated": 0})
        self.assertEqual(self._comments(200), "before")
        self.assertIsNone(self._comments(202))

    def test_every_failure_is_reported_not_just_the_first(self) -> None:
        errors, _ = self._run(
            _spec_csv(_spec_row(id="BAD1"), _spec_row(id="200"), _spec_row(id="BAD2"))
        )
        self.assertEqual(len(errors), 2)

    def test_a_clean_file_is_saved(self) -> None:
        errors, counts = self._run(_spec_csv(_spec_row(id="200", comments="ok")))
        self.assertEqual(errors, [])
        self.assertEqual(counts["specimens_inserted"], 1)
        self.assertEqual(self._comments(200), "ok")


class UpsertSpecimenUpdatedAtTest(TestCase):
    def setUp(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=0")

    def tearDown(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=1")

    def _upload(self, row: str) -> None:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".specimen.csv", delete=False
        ) as f:
            f.write(_spec_csv(row))
        _upsert_specimen_data(f.name)

    def _updated_at(self) -> object:
        with connection.cursor() as c:
            c.execute("SELECT updated_at FROM specimen WHERE id=200")
            return c.fetchone()[0]

    def _age_the_row(self) -> None:
        with connection.cursor() as c:
            c.execute(
                "UPDATE specimen SET updated_at='2020-01-01 00:00:00' WHERE id=200"
            )

    def test_a_changed_value_bumps_updated_at(self) -> None:
        self._upload(_spec_row(id="200", comments="a"))
        self._age_the_row()
        self._upload(_spec_row(id="200", comments="b"))
        self.assertNotEqual(str(self._updated_at()), "2020-01-01 00:00:00")

    def test_an_unchanged_row_leaves_updated_at_alone(self) -> None:
        self._upload(_spec_row(id="200", comments="a"))
        self._age_the_row()
        self._upload(_spec_row(id="200", comments="a"))
        self.assertEqual(str(self._updated_at()), "2020-01-01 00:00:00")


class UpsertTeethRollbackTest(TestCase):
    """Verify that a row-level error doesn't roll back surrounding rows."""

    def setUp(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=0")
            c.execute(
                "INSERT IGNORE INTO specimen (id, taxonomic_type_id, updated_at)"
                " VALUES (100, 1, NOW()), (101, 1, NOW())"
            )

    def tearDown(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=1")

    def _run(
        self, sess_content: str, scalar_content: str
    ) -> tuple[list[str], dict[str, int]]:
        with (
            tempfile.NamedTemporaryFile(
                mode="w", suffix=".sess.csv", delete=False
            ) as sf,
            tempfile.NamedTemporaryFile(
                mode="w", suffix=".scalar.csv", delete=False
            ) as scf,
        ):
            sf.write(sess_content)
            scf.write(scalar_content)
        return _upsert_teeth_data(sf.name, scf.name, set())

    def test_failed_session_does_not_roll_back_subsequent_sessions(self) -> None:
        # Row with id="BADID" causes a DB error (non-numeric PK).
        # Sessions 1 and 3 are valid and should still be written.
        csv = _sess_csv(
            "1,9,2,100,1,5,first,teeth",
            "BADID,9,2,100,1,5,bad,teeth",
            "3,9,2,101,1,5,third,teeth",
        )
        errors, counts = self._run(csv, _scalar_csv())
        self.assertEqual(len(errors), 1)
        self.assertIn("BADID", errors[0])
        with connection.cursor() as c:
            c.execute("SELECT comments FROM session WHERE id=1")
            self.assertEqual(c.fetchone()[0], "first")
            c.execute("SELECT comments FROM session WHERE id=3")
            self.assertEqual(c.fetchone()[0], "third")
        self.assertEqual(counts["sessions_inserted"], 2)


class FormatDbErrorTest(SimpleTestCase):
    def _fk_error(self, col: str, ref_table: str) -> Exception:
        return Exception(
            f"(1452, 'Cannot add or update a child row: a foreign key constraint "
            f"fails (`db`.`specimen`, CONSTRAINT `specimen_{col}_fk` "
            f"FOREIGN KEY (`{col}`) REFERENCES `{ref_table}` (`id`))')"
        )

    def test_fk_error_produces_clean_message(self) -> None:
        row = {"id": "53097", "institute_id": "42"}
        msg = _format_db_error(self._fk_error("institute_id", "institute"), row)
        self.assertEqual(msg, "No institute with id 42 exists.")

    def test_fk_error_different_column(self) -> None:
        row = {"id": "100", "taxon_id": "999"}
        msg = _format_db_error(self._fk_error("taxon_id", "taxon"), row)
        self.assertEqual(msg, "No taxon with id 999 exists.")

    def test_non_fk_error_returns_raw_message(self) -> None:
        row = {"id": "1"}
        msg = _format_db_error(Exception("some unexpected error"), row)
        self.assertEqual(msg, "some unexpected error")

    def test_missing_col_value_shows_question_mark(self) -> None:
        row = {"id": "1"}  # institute_id not present
        msg = _format_db_error(self._fk_error("institute_id", "institute"), row)
        self.assertEqual(msg, "No institute with id ? exists.")

    def test_column_value_errors_name_the_column(self) -> None:
        cases = {
            (1366, "Incorrect integer value: '' for column 'institute_id' at row 1"): (
                "institute_id is blank or not valid."
            ),
            (1048, "Column 'sex_id' cannot be null"): "sex_id is missing.",
            (1265, "Data truncated for column 'mass' at row 1"): (
                "mass has a value that is not allowed."
            ),
            (1406, "Data too long for column 'hypocode' at row 1"): (
                "hypocode is too long."
            ),
            (1264, "Out of range value for column 'mass' at row 1"): (
                "mass is out of range."
            ),
        }
        for args, expected in cases.items():
            self.assertEqual(_format_db_error(Exception(*args), {"id": "1"}), expected)

    def test_column_value_error_uses_csv_header_when_given(self) -> None:
        err = Exception(1366, "Incorrect integer value: 'x' for column 'country_id'")
        msg = _format_db_error(err, {}, {"country_id": "countryID"})
        self.assertEqual(msg, "countryID is blank or not valid.")

    def test_unknown_error_code_returns_raw_message(self) -> None:
        err = Exception(1062, "Duplicate entry '5' for key 'PRIMARY'")
        self.assertEqual(_format_db_error(err, {}), str(err))


class RealDbErrorTest(TestCase):
    def test_real_blank_integer_error_is_recognised(self) -> None:
        from django.db import connection

        with connection.cursor() as cursor:
            try:
                cursor.execute(
                    "INSERT INTO specimen (id, institute_id) VALUES (%s, %s)",
                    ["1", ""],
                )
            except Exception as e:
                msg = _format_db_error(e, {})
            else:
                self.fail("expected the database to reject a blank institute_id")
        self.assertEqual(msg, "institute_id is blank or not valid.")


class CountryPreviewMatchesUpsertTest(TestCase):
    def test_counts_match_and_empty_comments_are_left_alone(self) -> None:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO country (id, country_name, comments) VALUES "
                "(901, 'Same', ''), (902, 'Also same', NULL), (903, 'Old', '')"
            )
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as f:
            f.write(
                "uniqueid,country name,Comments\n"
                "901,Same,\n902,Also same,\n903,New,\n904,Added,\n"
            )
        self.addCleanup(os.unlink, f.name)

        preview = _preview_country_counts(f.name)
        errors, counts = _upsert_country_data(f.name)

        self.assertEqual(errors, [])
        self.assertEqual(preview, {"countries_insert": 1, "countries_update": 1})
        self.assertEqual(counts, {"countries_inserted": 1, "countries_updated": 1})


class PreviewChangedRowDetailsTest(TestCase):
    def setUp(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=0")

    def tearDown(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=1")

    def _path(self, *rows: str) -> str:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".specimen.csv", delete=False
        ) as f:
            f.write(_spec_csv(*rows))
            return f.name

    def test_lists_each_changed_column_with_old_and_new_values(self) -> None:
        _upsert_specimen_data(self._path(_spec_row(id="200", comments="a", mass="500")))
        details: list[str] = []
        preview = _preview_specimen_counts(
            self._path(
                _spec_row(id="200", comments="b", mass="8164.62"),
                _spec_row(id="201", hypo="XYZ002"),
            ),
            details,
        )
        self.assertEqual(preview["specimens_update"], 1)
        self.assertEqual(preview["specimens_insert"], 1)
        self.assertEqual(
            details, ["200: mass '500.00000' -> '8164.62'; comments 'a' -> 'b'"]
        )

    def test_unchanged_rows_are_not_listed(self) -> None:
        path = self._path(_spec_row(id="200", mass="500.00"))
        _upsert_specimen_data(path)
        details: list[str] = []
        _preview_specimen_counts(path, details)
        self.assertEqual(details, [])


class ConfirmedPageChangedRowsTest(TestCase):
    def _page(self, job: dict) -> str:
        from django.contrib.auth.models import User
        from django.urls import reverse

        from web.views import _write_job  # type: ignore[attr-defined]

        self.client.force_login(
            User.objects.create_user("rows_staff", password="pw", is_staff=True)
        )
        _write_job("confirmedrows", job)
        return self.client.get(
            reverse("upload_status", kwargs={"job_id": "confirmedrows"})
        ).content.decode()

    def test_the_result_page_lists_the_changed_rows(self) -> None:
        html = self._page(
            {
                "done": True,
                "success": True,
                "errors": [],
                "confirmed": True,
                "kind": "specimen",
                "counts": {"specimens_inserted": 0, "specimens_updated": 1},
                "changed_rows": ["200: comments 'a' -> 'b'"],
            }
        )
        self.assertIn("Show the 1 changed row(s)", html)
        self.assertIn("200: comments", html)

    def test_the_result_page_links_back_to_the_upload_data_section(self) -> None:
        html = self._page(
            {
                "done": True,
                "success": True,
                "errors": [],
                "confirmed": True,
                "kind": "specimen",
                "counts": {"specimens_inserted": 0, "specimens_updated": 0},
            }
        )
        self.assertIn('href="/admin/#upload-data">Back to Upload data', html)


class LocalityAndCountryChangedRowsTest(TestCase):
    def setUp(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=0")

    def tearDown(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=1")

    def _csv(self, text: str) -> str:
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as f:
            f.write(text)
        self.addCleanup(os.unlink, f.name)
        return f.name

    def test_country_lists_changed_rows(self) -> None:
        with connection.cursor() as c:
            c.execute(
                "INSERT INTO country (id, country_name, comments) VALUES "
                "(901, 'Same', ''), (903, 'Old', '')"
            )
        details: list[str] = []
        preview = _preview_country_counts(
            self._csv(
                "uniqueid,country name,Comments\n901,Same,\n903,New,\n904,Added,\n"
            ),
            details,
        )
        self.assertEqual(preview, {"countries_insert": 1, "countries_update": 1})
        self.assertEqual(details, ["903: country_name 'Old' -> 'New'"])

    def test_locality_lists_changed_rows_and_ignores_tiny_coordinate_noise(
        self,
    ) -> None:
        with connection.cursor() as c:
            c.execute(
                "INSERT INTO locality (id, locality_name, continent_id, country_id,"
                " latitude, longitude, comments) VALUES"
                " (801, 'A', 1, 1, 12.34561, 5.0, ''),"
                " (802, 'B', 1, 1, 1.0, 2.0, '')"
            )
        details: list[str] = []
        preview = _preview_locality_counts(
            self._csv(
                "id,locality_name,cont,countryID,latitude,longitud,comments\n"
                "801,A,1,1,12.34562,5.0,\n"
                "802,B2,1,1,1.0,2.0,\n"
            ),
            details,
        )
        self.assertEqual(preview, {"localities_insert": 0, "localities_update": 1})
        self.assertEqual(details, ["802: locality_name 'B' -> 'B2'"])


class DoneAndCancelRedirectTest(TestCase):
    def _post(self, action: str) -> str:
        from django.contrib.auth.models import User
        from django.urls import reverse

        from web.views import _write_job  # type: ignore[attr-defined]

        self.client.force_login(
            User.objects.create_user("done_staff", password="pw", is_staff=True)
        )
        _write_job(
            "donejob",
            {
                "done": True,
                "success": True,
                "errors": [],
                "kind": "specimen",
                "specimen_path": "/nonexistent/specimen.csv",
                "preview": {"specimens_insert": 0, "specimens_update": 0},
            },
        )
        response = self.client.post(
            reverse("upload_status", kwargs={"job_id": "donejob"}),
            {"action": action},
        )
        return response["Location"]

    def test_done_returns_to_the_upload_data_section(self) -> None:
        self.assertEqual(self._post("done"), "/admin/#upload-data")

    def test_cancel_still_returns_to_the_same_upload_page(self) -> None:
        self.assertEqual(self._post("cancel"), "/admin/upload/specimen/")
