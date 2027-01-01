import io
import subprocess
import sys
import tempfile
from pathlib import Path

from django.contrib.auth.models import User
from django.db import connection
from django.test import SimpleTestCase
from django.urls import reverse

from web.tests.test_teeth_replace import TeethDatabaseTestCase, _files
from web.views import (  # type: ignore[attr-defined]
    _SKULL,
    _get_backups,
    _preview_reload_counts,
    _replace_scalar_data,
    _unexplained_estimates,
    _write_job,
)

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
HEADER = "UNIQUEID,HYPOCODE,OBSERVER,SEXNO,GROUP_id,cast,104,105,comments,,\n"


class CreateSkullScalarTest(SimpleTestCase):
    def run_script(self, body: str) -> tuple[int, str, list[str], list[str]]:
        with tempfile.TemporaryDirectory() as tmp:
            skull, sess, scalar = (Path(tmp) / n for n in ("in", "sess", "scalar"))
            skull.write_text(HEADER + body)
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS / "create_skull_scalar.py"),
                    "--skull",
                    str(skull),
                    "--sess",
                    str(sess),
                    "--scalar",
                    str(scalar),
                ],
                capture_output=True,
                text=True,
                cwd=SCRIPTS,
            )
            return (
                result.returncode,
                result.stdout,
                io.StringIO(sess.read_text()).read().splitlines()[1:],
                io.StringIO(scalar.read_text()).read().splitlines()[1:],
            )

    def test_rows_become_numbered_sessions_and_measurements(self) -> None:
        code, out, sessions, scalars = self.run_script(
            "1001,CGU 001,9,1,2,1,86.5,,worn,,\n"
            ",,,,,,,,,,\n"
            "1002,CGU 002,9,2,4,2,109  e,75e,,,\n"
        )
        self.assertEqual((code, out), (0, ""))
        self.assertEqual(
            sessions,
            [
                "10324,9,2,1001,1,4,worn,skull,CGU 001",
                "10325,9,4,1002,2,4,,skull,CGU 002",
            ],
        )
        self.assertEqual(
            scalars,
            [
                "200000,10324,104,86.5",
                "200001,10325,104,109 e",
                "200002,10325,105,75e",
            ],
        )

    def test_values_that_are_not_measurements_are_errors(self) -> None:
        code, out, _, _ = self.run_script(
            '1001,A,9,1,2,1,-,"12,5",,,\n1001,A,9,1,2,1,1,1,,,\n'
        )
        self.assertEqual(code, 1)
        self.assertIn("variable 104 has the value '-'", out)
        self.assertIn("variable 105 has the value '12,5'", out)
        self.assertIn("same specimen, observer, group and cast as row 2", out)


class SkullReplaceTest(TeethDatabaseTestCase):
    def test_replaces_skull_data_and_leaves_tooth_data_alone(self) -> None:
        self.add_session(1, 100)
        self.add_scalar(1, 1)
        self.add_session(10324, 101, "skull")
        self.add_scalar(200000, 10324)
        self.add_scalar(200001, 10324)
        sess, scalar = _files(["10324,9,2,102,1,4,new,skull"], ["200000,10324,225,7.5"])

        preview, missing, skipped, dropped = _preview_reload_counts(
            sess, scalar, _SKULL
        )
        errors, counts = _replace_scalar_data(sess, scalar, set(), _SKULL)

        self.assertEqual(
            (preview["sessions_delete"], preview["scalars_delete"]), (1, 2)
        )
        self.assertEqual(dropped, ["101"])
        self.assertEqual((missing, skipped, errors), ([], [], []))
        self.assertEqual(counts["scalars_deleted"], 2)
        self.assertEqual(self.ids("session"), [1, 10324])
        self.assertEqual(self.ids("data_scalar"), [1, 200000])
        self.assertEqual(
            self.row("SELECT specimen_id FROM session WHERE id=%s", [10324]), (102,)
        )


class EstimateWarningTest(TeethDatabaseTestCase):
    def test_only_estimates_the_comment_does_not_note_are_reported(self) -> None:
        with connection.cursor() as c:
            for id, label in ((130, "BIPG"), (192, "RAML")):
                c.execute(
                    "INSERT INTO variable (id, label, variable_name, laterality_id,"
                    " datatype_id) VALUES (%s, %s, 'x', 1, 1)",
                    [id, label],
                )
        sess, scalar = _files(
            ["10324,9,2,100,1,4,INBR est 63; BIPG est 75,skull"],
            ["1,10324,130,75e", "2,10324,192,26.4e", "3,10324,192,5"],
        )
        self.assertEqual(
            _unexplained_estimates(sess, scalar),
            [
                "Specimen 100: RAML is '26.4e'; the comment doesn't say "
                "'RAML est 26.4'."
            ],
        )


class ResultPageComparisonTest(TeethDatabaseTestCase):
    def test_the_result_page_keeps_the_comparison(self) -> None:
        self.client.force_login(
            User.objects.create_user("cmp_staff", password="pw", is_staff=True)
        )
        _write_job(
            "comparisonjob",
            {
                "done": True,
                "success": True,
                "errors": [],
                "confirmed": True,
                "kind": "skull",
                "data_noun": "skull",
                "counts": {
                    "sessions_inserted": 1,
                    "scalars_deleted": 40,
                    "scalars_inserted": 45,
                },
                "comparison": {
                    "specimens": {"new": 3},
                    "measurements": {"inserted": 7, "deleted": 2},
                    "sessions": {},
                },
            },
        )
        url = reverse("upload_status", kwargs={"job_id": "comparisonjob"})
        html = self.client.get(url).content.decode()
        self.assertIn("Compared with the skull data", html)
        self.assertIn("Measurement values added: 7", html)
        self.assertIn("Measurement values removed: 2", html)
        self.assertIn("data that was there before", html)
        self.assertIn("Measurements before: 40", html)
        self.assertIn("Measurements now: 45", html)
        self.assertNotIn("Measurements deleted:", html.split("Measurement values")[0])
        self.assertNotIn("<pre></pre>", html)


class BackupListOrderTest(TeethDatabaseTestCase):
    def test_restore_page_tables_are_alphabetical(self) -> None:
        tables = list(_get_backups())
        self.assertEqual(tables, sorted(tables))
