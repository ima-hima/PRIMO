import tempfile
from typing import Any

from django.db import connection
from django.test import TestCase

from web.views import (  # type: ignore[attr-defined]
    _preview_reload_counts,
    _reference_errors,
    _replace_scalar_data,
)

SESSION_HEADER = (
    "id,observer_id,group_id,specimen_id,original_id,protocol_id,comments,filename\n"
)
SCALAR_HEADER = "id,session_id,variable_id,value\n"


def _write(content: str) -> str:
    with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
        f.write(content)
        return f.name


def _files(sessions: list[str], scalars: list[str]) -> tuple[str, str]:
    return (
        _write(SESSION_HEADER + "".join(r + "\n" for r in sessions)),
        _write(SCALAR_HEADER + "".join(r + "\n" for r in scalars)),
    )


class TeethDatabaseTestCase(TestCase):
    """Sets up specimens and helpers; key checking is off like the real data."""

    def setUp(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=0")
            c.execute(
                "INSERT IGNORE INTO specimen (id, taxonomic_type_id, updated_at)"
                " VALUES (100, 1, NOW()), (101, 1, NOW()), (102, 1, NOW())"
            )

    def tearDown(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=1")

    def add_session(
        self, id: int, specimen: int, filename: str | None = "teeth"
    ) -> None:
        with connection.cursor() as c:
            c.execute(
                "INSERT INTO session (id, observer_id, specimen_id, protocol_id,"
                " comments, filename, group_id, original_id, updated_at)"
                " VALUES (%s, 9, %s, 5, 'old', %s, 2, 1, NOW())",
                [id, specimen, filename],
            )

    def add_scalar(self, id: int, session: int, variable: int = 225) -> None:
        with connection.cursor() as c:
            c.execute(
                "INSERT INTO data_scalar (id, session_id, variable_id, value,"
                " updated_at) VALUES (%s, %s, %s, 'old', NOW())",
                [id, session, variable],
            )

    def ids(self, table: str) -> list[int]:
        with connection.cursor() as c:
            c.execute(f"SELECT id FROM {table} ORDER BY id")
            return [r[0] for r in c.fetchall()]

    def row(self, sql: str, params: list[Any]) -> tuple:
        with connection.cursor() as c:
            c.execute(sql, params)
            return c.fetchone()


class ReplaceTeethDataTest(TeethDatabaseTestCase):
    def test_file_contents_replace_existing_teeth_data(self) -> None:
        self.add_session(1, 100)
        self.add_scalar(1, 1)
        sess, scalar = _files(
            ['1,7,3,101,2,5,"worn, broken",teeth', "2,7,3,102,1,5,,teeth"],
            ["1,1,225,1.1", "2,1,226,2.2", "3,2,225,3.3"],
        )
        errors, counts = _replace_scalar_data(sess, scalar, set())
        self.assertEqual(errors, [])
        self.assertEqual(
            counts,
            {
                "sessions_deleted": 1,
                "reload_specimens_deleted": 1,
                "reload_specimens_inserted": 2,
                "scalars_deleted": 1,
                "sessions_inserted": 2,
                "scalars_inserted": 3,
            },
        )
        self.assertEqual(self.ids("session"), [1, 2])
        self.assertEqual(self.ids("data_scalar"), [1, 2, 3])
        self.assertEqual(
            self.row(
                "SELECT specimen_id, observer_id, group_id, original_id, comments,"
                " filename FROM session WHERE id=1",
                [],
            ),
            (101, 7, 3, 2, "worn, broken", "teeth"),
        )
        self.assertEqual(
            self.row(
                "SELECT session_id, variable_id, value FROM data_scalar WHERE id=3", []
            ),
            (2, 225, "3.3"),
        )

    def test_a_specimen_keeps_one_session_per_observer(self) -> None:
        sess, scalar = _files(
            ["1,3,2,100,1,5,,teeth", "2,7,2,100,1,5,,teeth"],
            ["1,1,225,1.1", "2,2,225,2.2"],
        )
        errors, _ = _replace_scalar_data(sess, scalar, set())
        self.assertEqual(errors, [])
        self.assertEqual(self.ids("session"), [1, 2])

    def test_skull_data_is_left_alone(self) -> None:
        self.add_session(1, 100)
        self.add_scalar(1, 1)
        self.add_session(10324, 101, "skull")
        self.add_scalar(200000, 10324)
        sess, scalar = _files(["1,9,2,102,1,5,,teeth"], ["1,1,225,1.1"])
        errors, counts = _replace_scalar_data(sess, scalar, set())
        self.assertEqual(errors, [])
        self.assertEqual(self.ids("session"), [1, 10324])
        self.assertEqual(self.ids("data_scalar"), [1, 200000])
        self.assertEqual(counts["sessions_deleted"], 1)
        self.assertEqual(
            self.row("SELECT specimen_id FROM session WHERE id=1", []), (102,)
        )

    def test_sessions_without_a_filename_count_as_teeth(self) -> None:
        self.add_session(1, 100, None)
        sess, scalar = _files([], [])
        _, counts = _replace_scalar_data(sess, scalar, set())
        self.assertEqual(counts["sessions_deleted"], 1)
        self.assertEqual(self.ids("session"), [])

    def test_measurements_of_missing_sessions_are_removed(self) -> None:
        # Left behind by an old load; session 5 doesn't exist.
        self.add_scalar(50, 5)
        sess, scalar = _files(["5,9,2,100,1,5,,teeth"], ["1,5,225,1.1"])
        errors, counts = _replace_scalar_data(sess, scalar, set())
        self.assertEqual(errors, [])
        self.assertEqual(counts["scalars_deleted"], 1)
        self.assertEqual(self.ids("data_scalar"), [1])

    def test_skipped_sessions_are_not_inserted(self) -> None:
        sess, scalar = _files(
            ["1,9,2,100,1,5,,teeth", "2,9,2,101,1,5,,teeth"],
            ["1,1,225,1.1", "2,2,225,2.2"],
        )
        errors, counts = _replace_scalar_data(sess, scalar, {"2"})
        self.assertEqual(errors, [])
        self.assertEqual(self.ids("session"), [1])
        self.assertEqual(self.ids("data_scalar"), [1])
        self.assertEqual(counts["sessions_inserted"], 1)

    def test_an_error_changes_nothing(self) -> None:
        self.add_session(1, 100)
        self.add_scalar(1, 1)
        sess, scalar = _files(
            ["1,9,2,101,1,5,new,teeth", "BADID,9,2,102,1,5,bad,teeth"],
            ["1,1,225,1.1"],
        )
        errors, counts = _replace_scalar_data(sess, scalar, set())
        self.assertEqual(len(errors), 1)
        self.assertIn("Nothing was changed", errors[0])
        self.assertEqual(counts["sessions_inserted"], 0)
        self.assertEqual(self.ids("session"), [1])
        self.assertEqual(self.ids("data_scalar"), [1])
        self.assertEqual(
            self.row("SELECT comments FROM session WHERE id=1", []), ("old",)
        )

    def test_numbers_that_would_reach_skull_data_are_refused(self) -> None:
        self.add_session(10324, 101, "skull")
        self.add_scalar(200000, 10324)
        sess, scalar = _files(["1,9,2,100,1,5,,teeth"], ["200000,1,225,1.1"])
        errors, _ = _replace_scalar_data(sess, scalar, set())
        self.assertEqual(len(errors), 1)
        self.assertIn("too many tooth measurements", errors[0])
        self.assertEqual(self.ids("data_scalar"), [200000])
        self.assertEqual(self.ids("session"), [10324])

    def test_empty_files_just_clear_the_teeth_data(self) -> None:
        self.add_session(1, 100)
        sess, scalar = _files([], [])
        errors, counts = _replace_scalar_data(sess, scalar, set())
        self.assertEqual(errors, [])
        self.assertEqual(counts["sessions_deleted"], 1)
        self.assertEqual(self.ids("session"), [])


class PreviewTeethCountsTest(TeethDatabaseTestCase):
    def test_counts_deletes_inserts_missing_and_dropped_specimens(self) -> None:
        self.add_session(1, 100)  # specimen 100 is in the file
        self.add_scalar(1, 1)
        self.add_session(2, 101)  # specimen 101 is not in the file
        self.add_scalar(2, 2)
        self.add_scalar(3, 2)
        self.add_session(10324, 102, "skull")
        self.add_scalar(200000, 10324)
        sess, scalar = _files(
            ["1,9,2,100,1,5,,teeth", "2,9,2,999,1,5,,teeth"],
            ["1,1,225,1.1", "2,1,226,2.2", "3,2,225,3.3"],
        )
        counts, missing, skipped, dropped = _preview_reload_counts(sess, scalar)
        self.assertEqual(
            counts,
            {
                "sessions_delete": 2,
                "scalars_delete": 3,
                "sessions_insert": 1,
                "scalars_insert": 2,
                "reload_specimens_delete": 2,
                "reload_specimens_insert": 1,
            },
        )
        self.assertEqual(missing, ["999"])
        self.assertEqual(skipped, ["2"])
        self.assertEqual(dropped, ["101"])

    def test_warning_lists_name_the_specimens_that_have_names(self) -> None:
        with connection.cursor() as c:
            c.execute("UPDATE specimen SET hypocode='CGU 101' WHERE id=101")
        self.add_session(1, 100)
        self.add_session(2, 101)  # named, not in the file
        self.add_session(3, 555)  # no specimen record, not in the file
        sess = _write(
            "id,observer_id,group_id,specimen_id,original_id,protocol_id,comments,"
            "filename,hypocode\n"
            "1,9,2,100,1,5,,teeth,\n"
            "2,9,2,999,1,5,,teeth,NEW 999\n"
        )
        scalar = _write(SCALAR_HEADER)
        _, missing, _, dropped = _preview_reload_counts(sess, scalar)
        self.assertEqual(missing, ["999 (NEW 999)"])
        self.assertEqual(dropped, ["101 (CGU 101)", "555 (no specimen record)"])

    def test_empty_database_and_files(self) -> None:
        sess, scalar = _files([], [])
        counts, missing, skipped, dropped = _preview_reload_counts(sess, scalar)
        self.assertEqual(sum(counts.values()), 0)
        self.assertEqual((missing, skipped, dropped), ([], [], []))

    def test_preview_matches_what_the_replacement_does(self) -> None:
        self.add_session(1, 100)
        self.add_scalar(1, 1)
        self.add_scalar(9, 77)  # stray
        sess, scalar = _files(
            ["1,9,2,100,1,5,,teeth", "2,9,2,101,1,5,,teeth"],
            ["1,1,225,1.1", "2,2,225,2.2"],
        )
        counts, _, skipped, _ = _preview_reload_counts(sess, scalar)
        _, done = _replace_scalar_data(sess, scalar, set(skipped))
        self.assertEqual(counts["sessions_delete"], done["sessions_deleted"])
        self.assertEqual(counts["scalars_delete"], done["scalars_deleted"])
        self.assertEqual(counts["sessions_insert"], done["sessions_inserted"])
        self.assertEqual(counts["scalars_insert"], done["scalars_inserted"])
        self.assertEqual(
            counts["reload_specimens_delete"], done["reload_specimens_deleted"]
        )
        self.assertEqual(
            counts["reload_specimens_insert"], done["reload_specimens_inserted"]
        )
        self.assertEqual(done["reload_specimens_inserted"], 2)


class TeethReferenceErrorsTest(TeethDatabaseTestCase):
    def test_unknown_observer_variable_and_protocol_are_reported(self) -> None:
        sess, scalar = _files(["1,987654,2,100,1,5,,teeth"], ["1,1,987655,1.1"])
        errors = _reference_errors(sess, scalar)
        self.assertIn("No observer with id 987654 exists (specimen 100).", errors)
        self.assertIn("No variable with id 987655 exists.", errors)

    def test_blank_observer_is_not_an_error(self) -> None:
        sess, scalar = _files(["1,,2,100,,,,teeth"], [])
        self.assertEqual(_reference_errors(sess, scalar), [])


class UploadStatusIdListTest(TestCase):
    def _page(self, dropped: list[str]) -> str:
        from django.contrib.auth.models import User
        from django.urls import reverse

        from web.views import _write_job  # type: ignore[attr-defined]

        user = User.objects.create_user("ids_staff", password="pw", is_staff=True)
        self.client.force_login(user)
        _write_job(
            "idlisttest",
            {
                "done": True,
                "success": True,
                "errors": [],
                "preview": {
                    "sessions_delete": 1,
                    "scalars_delete": 1,
                    "sessions_insert": 1,
                    "scalars_insert": 1,
                },
                "dropped_specimens": dropped,
                "total_dropped": len(dropped),
                "filename": "t.csv",
                "kind": "teeth",
            },
        )
        return self.client.get(
            reverse("upload_status", kwargs={"job_id": "idlisttest"})
        ).content.decode()

    def test_long_list_shows_first_25_and_the_entire_list_in_details(self) -> None:
        html = self._page([str(1000 + i) for i in range(40)])
        head, _, rest = html.partition("<details>")
        self.assertIn("1024", head)
        self.assertNotIn("1025", head)
        self.assertIn("15 more. Show the entire list.", rest)
        self.assertIn("1000", rest)  # the entire list, not just the rest
        self.assertIn("1039", rest)

    def test_short_list_has_no_details(self) -> None:
        html = self._page([str(1000 + i) for i in range(10)])
        self.assertIn("1009", html)
        self.assertNotIn("<details>", html)
