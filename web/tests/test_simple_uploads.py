import tempfile

from django.db import connection
from django.test import SimpleTestCase, TestCase

from web.views import (  # type: ignore[attr-defined]
    _INSTITUTE_UPLOAD,
    _OBSERVER_UPLOAD,
    _TAXON_UPLOAD,
    _VARIABLE_UPLOAD,
    _preview_country_counts,
    _preview_simple_counts,
    _upsert_simple_data,
    _validate_country_csv,
    _validate_locality_csv,
    _validate_simple_csv,
)

INSTITUTE_HEADER = "id,instabbr,instname,instdept,locality_id,comments\n"
OBSERVER_HEADER = "uniqueid,name,initials,comments\n"
TAXON_HEADER = "id,taxon_id,rank_id,taxoname,ef,exp,comments\n"
VARIABLE_HEADER = "id,Label,Name,Laterali_id,datatype_id,paired,Comments\n"


def _path(content: str) -> str:
    with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
        f.write(content)
        return f.name


def _inst_csv(*rows: str) -> str:
    return INSTITUTE_HEADER + "\n".join(rows) + "\n"


def _inst_row(
    id: str = "10",
    abbr: str = "UNK",
    name: str = "Unknown Museum",
    dept: str = "",
    locality_id: str = "10000",
    comments: str = "",
) -> str:
    return f"{id},{abbr},{name},{dept},{locality_id},{comments}"


def _obs_csv(*rows: str) -> str:
    return OBSERVER_HEADER + "\n".join(rows) + "\n"


class ValidateInstituteCsvTest(SimpleTestCase):
    def _validate(self, content: str) -> list[str]:
        return _validate_simple_csv(_INSTITUTE_UPLOAD, _path(content))

    def test_valid_rows_produce_no_errors(self) -> None:
        self.assertEqual(
            self._validate(_inst_csv(_inst_row(), _inst_row(id="11", abbr="AMN"))), []
        )

    def test_missing_id_reported(self) -> None:
        errors = self._validate(_inst_csv(",UNK,Unknown Museum,,,"))
        self.assertTrue(any("missing id" in e for e in errors))

    def test_non_numeric_id_reported(self) -> None:
        errors = self._validate(_inst_csv(_inst_row(id="abc")))
        self.assertTrue(any("not a whole number" in e for e in errors))

    def test_missing_name_reported(self) -> None:
        errors = self._validate(_inst_csv(_inst_row(id="10", name="")))
        self.assertTrue(any("missing institute instname" in e for e in errors))

    def test_duplicate_id_reported_once(self) -> None:
        errors = self._validate(
            _inst_csv(_inst_row(id="10"), _inst_row(id="10"), _inst_row(id="10"))
        )
        self.assertEqual(
            len([e for e in errors if "Repeated institute id: 10" in e]), 1
        )

    def test_too_long_abbreviation_reported(self) -> None:
        errors = self._validate(_inst_csv(_inst_row(abbr="X" * 17)))
        self.assertTrue(any("instabbr" in e and "limit is 16" in e for e in errors))

    def test_blank_rows_ignored(self) -> None:
        self.assertEqual(self._validate(_inst_csv(_inst_row(), ",,,,,")), [])

    def test_bom_stripped(self) -> None:
        with tempfile.NamedTemporaryFile(mode="wb", suffix=".csv", delete=False) as f:
            f.write(("﻿" + _inst_csv(_inst_row())).encode("utf-8"))
        self.assertEqual(_validate_simple_csv(_INSTITUTE_UPLOAD, f.name), [])

    def test_windows_1252_file_accepted(self) -> None:
        with tempfile.NamedTemporaryFile(mode="wb", suffix=".csv", delete=False) as f:
            f.write(_inst_csv(_inst_row(name="Muséum")).encode("cp1252"))
        self.assertEqual(_validate_simple_csv(_INSTITUTE_UPLOAD, f.name), [])


class ValidateObserverCsvTest(SimpleTestCase):
    def _validate(self, content: str) -> list[str]:
        return _validate_simple_csv(_OBSERVER_UPLOAD, _path(content))

    def test_valid_rows_produce_no_errors(self) -> None:
        self.assertEqual(self._validate(_obs_csv('1,"Frost, Stephen",SF,note')), [])

    def test_missing_name_reported(self) -> None:
        errors = self._validate(_obs_csv("1,,SF,"))
        self.assertTrue(any("missing observer name" in e for e in errors))

    def test_initials_longer_than_four_reported(self) -> None:
        errors = self._validate(_obs_csv("1,Someone,ABCDE,"))
        self.assertTrue(any("initials" in e and "limit is 4" in e for e in errors))

    def test_old_id_header_accepted(self) -> None:
        self.assertEqual(
            self._validate("id,name,initials,comments\n1,Someone,SO,\n"), []
        )

    def test_duplicate_id_reported(self) -> None:
        errors = self._validate(_obs_csv("1,A,A,", "1,B,B,"))
        self.assertTrue(any("Repeated observer id: 1" in e for e in errors))


class UpsertInstituteTest(TestCase):
    def setUp(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=0")

    def tearDown(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=1")

    def _run(self, content: str) -> tuple[list[str], dict[str, int]]:
        return _upsert_simple_data(_INSTITUTE_UPLOAD, _path(content))

    def _preview(self, content: str) -> dict[str, int]:
        return _preview_simple_counts(_INSTITUTE_UPLOAD, _path(content))

    def test_inserts_new_institute(self) -> None:
        errors, counts = self._run(_inst_csv(_inst_row(id="500")))
        self.assertEqual(errors, [])
        self.assertEqual(counts, {"inserted": 1, "updated": 0})

    def test_updates_existing_institute(self) -> None:
        self._run(_inst_csv(_inst_row(id="500", name="Old Name")))
        errors, counts = self._run(_inst_csv(_inst_row(id="500", name="New Name")))
        self.assertEqual(errors, [])
        self.assertEqual(counts, {"inserted": 0, "updated": 1})
        with connection.cursor() as c:
            c.execute("SELECT institute_name FROM institute WHERE id=500")
            self.assertEqual(c.fetchone()[0], "New Name")

    def test_noop_counts_as_neither(self) -> None:
        self._run(_inst_csv(_inst_row(id="500")))
        _, counts = self._run(_inst_csv(_inst_row(id="500")))
        self.assertEqual(counts, {"inserted": 0, "updated": 0})

    def test_blank_locality_defaults_to_10000(self) -> None:
        self._run(_inst_csv(_inst_row(id="500", locality_id="")))
        with connection.cursor() as c:
            c.execute("SELECT locality_id FROM institute WHERE id=500")
            self.assertEqual(c.fetchone()[0], 10000)

    def test_blank_optional_values_stored_as_null(self) -> None:
        self._run(_inst_csv(_inst_row(id="500", abbr="", dept="", comments="")))
        with connection.cursor() as c:
            c.execute(
                "SELECT abbr, institute_department, comments FROM institute "
                "WHERE id=500"
            )
            self.assertEqual(c.fetchone(), (None, None, None))

    def test_empty_database_value_and_blank_csv_value_are_not_a_change(self) -> None:
        with connection.cursor() as c:
            c.execute(
                "INSERT INTO institute (id, institute_name, locality_id, comments) "
                "VALUES (500, 'X', 10000, '')"
            )
        csv_text = _inst_csv(_inst_row(id="500", name="X", abbr="", comments=""))
        self.assertEqual(self._preview(csv_text), {"insert": 0, "update": 0})
        _, counts = self._run(csv_text)
        self.assertEqual(counts, {"inserted": 0, "updated": 0})

    def test_spaces_around_values_are_ignored(self) -> None:
        self._run(_inst_csv(_inst_row(id="500", name="Museum")))
        csv_text = _inst_csv(_inst_row(id="500", name="  Museum  "))
        self.assertEqual(self._preview(csv_text), {"insert": 0, "update": 0})
        _, counts = self._run(csv_text)
        self.assertEqual(counts, {"inserted": 0, "updated": 0})

    def test_case_only_change_is_an_update_in_preview_and_upload(self) -> None:
        self._run(_inst_csv(_inst_row(id="500", name="museum")))
        csv_text = _inst_csv(_inst_row(id="500", name="Museum"))
        self.assertEqual(self._preview(csv_text), {"insert": 0, "update": 1})
        _, counts = self._run(csv_text)
        self.assertEqual(counts, {"inserted": 0, "updated": 1})

    def test_rows_missing_from_csv_are_left_alone(self) -> None:
        self._run(_inst_csv(_inst_row(id="500"), _inst_row(id="501")))
        self._run(_inst_csv(_inst_row(id="500")))
        with connection.cursor() as c:
            c.execute("SELECT COUNT(*) FROM institute WHERE id IN (500, 501)")
            self.assertEqual(c.fetchone()[0], 2)

    def test_blank_id_row_silently_skipped(self) -> None:
        errors, counts = self._run(_inst_csv(_inst_row(id="500"), ",UNK,X,,,"))
        self.assertEqual(errors, [])
        self.assertEqual(counts["inserted"], 1)

    def test_empty_csv_produces_no_errors(self) -> None:
        errors, counts = self._run(INSTITUTE_HEADER)
        self.assertEqual(errors, [])
        self.assertEqual(counts, {"inserted": 0, "updated": 0})

    def test_fk_violation_reported_as_error(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=1")
        errors, counts = self._run(_inst_csv(_inst_row(id="500", locality_id="99999")))
        self.assertEqual(len(errors), 1)
        self.assertIn("locality", errors[0])
        self.assertEqual(counts["inserted"], 0)

    def test_preview_counts_new_and_existing(self) -> None:
        self._run(_inst_csv(_inst_row(id="500", name="Old")))
        counts = self._preview(
            _inst_csv(_inst_row(id="500", name="New"), _inst_row(id="501"))
        )
        self.assertEqual(counts, {"insert": 1, "update": 1})

    def test_preview_of_empty_csv_is_zero(self) -> None:
        self.assertEqual(self._preview(INSTITUTE_HEADER), {"insert": 0, "update": 0})


class UpsertObserverTest(TestCase):
    def _run(self, content: str) -> tuple[list[str], dict[str, int]]:
        return _upsert_simple_data(_OBSERVER_UPLOAD, _path(content))

    def test_inserts_then_updates(self) -> None:
        errors, counts = self._run(_obs_csv('900,"Frost, Stephen",SF,note'))
        self.assertEqual((errors, counts), ([], {"inserted": 1, "updated": 0}))
        _, counts = self._run(_obs_csv('900,"Frost, Steve",SF,note'))
        self.assertEqual(counts, {"inserted": 0, "updated": 1})
        with connection.cursor() as c:
            c.execute("SELECT researcher_name, initials FROM observer WHERE id=900")
            self.assertEqual(c.fetchone(), ("Frost, Steve", "SF"))

    def test_preview_matches_upload(self) -> None:
        self._run(_obs_csv("900,A,A,", "901,B,B,"))
        csv_text = _obs_csv("900,A,A,", "901,B2,B,", "902,C,C,")
        preview = _preview_simple_counts(_OBSERVER_UPLOAD, _path(csv_text))
        _, counts = self._run(csv_text)
        self.assertEqual(preview, {"insert": 1, "update": 1})
        self.assertEqual(counts, {"inserted": 1, "updated": 1})


def _taxon_csv(*rows: str) -> str:
    return TAXON_HEADER + "\n".join(rows) + "\n"


def _variable_csv(*rows: str) -> str:
    return VARIABLE_HEADER + "\n".join(rows) + "\n"


class _NoForeignKeysTestCase(TestCase):
    def setUp(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=0")

    def tearDown(self) -> None:
        with connection.cursor() as c:
            c.execute("SET FOREIGN_KEY_CHECKS=1")

    def _value(self, sql: str) -> tuple:
        with connection.cursor() as c:
            c.execute(sql)
            return c.fetchone()


class TaxonUploadTest(_NoForeignKeysTestCase):
    def _validate(self, content: str) -> list[str]:
        return _validate_simple_csv(_TAXON_UPLOAD, _path(content))

    def _run(self, content: str) -> tuple[list[str], dict[str, int]]:
        return _upsert_simple_data(_TAXON_UPLOAD, _path(content))

    def test_valid_file(self) -> None:
        errors = self._validate(
            _taxon_csv("1,,6,Cercopithecidae,E,false,", "2,1,7,Colobinae,F,true,x")
        )
        self.assertEqual(errors, [])

    def test_fossil_and_expand_codes_are_converted(self) -> None:
        self._run(
            _taxon_csv(
                "800,,6,A,F,true,",
                "801,800,7,B,E,false,",
                "802,800,7,C,,false,",
                "803,800,7,D,f,TRUE,",
            )
        )
        rows = {}
        with connection.cursor() as c:
            c.execute("SELECT id, fossil_id, expand_in_tree FROM taxon WHERE id >= 800")
            rows = {r[0]: r[1:] for r in c.fetchall()}
        self.assertEqual(rows, {800: (1, 1), 801: (2, 0), 802: (2, 0), 803: (1, 1)})

    def test_other_fossil_values_are_flagged(self) -> None:
        errors = self._validate(_taxon_csv("1,,6,A,U,false,"))
        self.assertTrue(any("not F or E" in e for e in errors))

    def test_bad_expand_value_flagged(self) -> None:
        errors = self._validate(_taxon_csv("1,,6,A,E,maybe,"))
        self.assertTrue(any("not true or false" in e for e in errors))

    def test_blank_parent_is_stored_as_zero(self) -> None:
        self._run(_taxon_csv("800,,6,A,E,false,"))
        self.assertEqual(self._value("SELECT parent_id FROM taxon WHERE id=800"), (0,))

    def test_parent_must_exist_in_file_or_database(self) -> None:
        errors = self._validate(_taxon_csv("800,,6,A,E,false,", "801,799,7,B,E,false,"))
        self.assertTrue(
            any("taxon_id 799 is not the id of any taxon" in e for e in errors)
        )
        self.assertEqual(
            self._validate(_taxon_csv("800,,6,A,E,false,", "801,800,7,B,E,false,")), []
        )

    def test_parent_may_come_later_in_the_file(self) -> None:
        self.assertEqual(
            self._validate(_taxon_csv("801,800,7,B,E,false,", "800,,6,A,E,false,")), []
        )

    def test_label_and_rank_required(self) -> None:
        errors = self._validate(_taxon_csv("1,,,,E,false,"))
        self.assertTrue(any("missing taxon taxoname" in e for e in errors))
        self.assertTrue(any("missing taxon rank_id" in e for e in errors))

    def test_tree_root_flag_is_never_changed(self) -> None:
        self._run(_taxon_csv("800,,6,A,E,false,"))
        with connection.cursor() as c:
            c.execute("UPDATE taxon SET tree_root=1 WHERE id=800")
        self._run(_taxon_csv("800,,6,A renamed,E,false,"))
        self.assertEqual(
            self._value("SELECT label, tree_root FROM taxon WHERE id=800"),
            ("A renamed", 1),
        )

    def test_preview_matches_upload_when_nothing_changes(self) -> None:
        text = _taxon_csv("800,,6,A,F,true,", "801,800,7,B,E,false,")
        self._run(text)
        self.assertEqual(
            _preview_simple_counts(_TAXON_UPLOAD, _path(text)),
            {"insert": 0, "update": 0},
        )
        self.assertEqual(self._run(text)[1], {"inserted": 0, "updated": 0})


class VariableUploadTest(_NoForeignKeysTestCase):
    def _validate(self, content: str) -> list[str]:
        return _validate_simple_csv(_VARIABLE_UPLOAD, _path(content))

    def _run(self, content: str) -> tuple[list[str], dict[str, int]]:
        return _upsert_simple_data(_VARIABLE_UPLOAD, _path(content))

    def test_valid_file(self) -> None:
        self.assertEqual(
            self._validate(
                _variable_csv(
                    "1,IN,Inion,3,4,0,c", "2,PP_L,Left,1,7,3,", "3,PP_R,Right,2,7,2,"
                )
            ),
            [],
        )

    def test_no_pair_is_stored_as_null_for_new_variables(self) -> None:
        self._run(_variable_csv("800,IN,Inion,3,4,0,", "801,BR,Bregma,3,4,,"))
        with connection.cursor() as c:
            c.execute("SELECT paired_with_id FROM variable WHERE id IN (800, 801)")
            self.assertEqual(c.fetchall(), ((None,), (None,)))

    def test_existing_zero_is_not_a_change(self) -> None:
        with connection.cursor() as c:
            c.execute(
                "INSERT INTO variable (id, label, variable_name, laterality_id, "
                "datatype_id, paired_with_id) VALUES (800, 'IN', 'Inion', 3, 4, 0)"
            )
        text = _variable_csv("800,IN,Inion,3,4,0,")
        self.assertEqual(
            _preview_simple_counts(_VARIABLE_UPLOAD, _path(text)),
            {"insert": 0, "update": 0},
        )
        self.assertEqual(self._run(text)[1], {"inserted": 0, "updated": 0})
        self.assertEqual(
            self._value("SELECT paired_with_id FROM variable WHERE id=800"), (0,)
        )

    def test_real_pair_is_an_update(self) -> None:
        self._run(_variable_csv("800,A,A,1,7,,", "801,B,B,2,7,,"))
        text = _variable_csv("800,A,A,1,7,801,", "801,B,B,2,7,800,")
        self.assertEqual(
            _preview_simple_counts(_VARIABLE_UPLOAD, _path(text)),
            {"insert": 0, "update": 2},
        )
        self.assertEqual(self._run(text)[1], {"inserted": 0, "updated": 2})

    def test_partner_must_exist(self) -> None:
        errors = self._validate(_variable_csv("1,A,A,1,7,99999,"))
        self.assertTrue(
            any("paired 99999 is not the id of any variable" in e for e in errors)
        )

    def test_label_and_laterality_required_and_numeric(self) -> None:
        errors = self._validate(_variable_csv("1,,A,,7,0,", "2,B,B,left,7,0,"))
        self.assertTrue(any("missing variable Label" in e for e in errors))
        self.assertTrue(any("missing variable Laterali_id" in e for e in errors))
        self.assertTrue(
            any("Laterali_id 'left' is not a whole number" in e for e in errors)
        )

    def test_long_label_flagged(self) -> None:
        errors = self._validate(_variable_csv("1," + "X" * 33 + ",A,1,7,0,"))
        self.assertTrue(any("limit is 32" in e for e in errors))


class SimpleUploadPagesTest(TestCase):
    def setUp(self) -> None:
        from django.contrib.auth import get_user_model

        user = get_user_model().objects.create_user(
            "staffer", password="pw", is_staff=True, is_superuser=True
        )
        self.client.force_login(user)

    def test_upload_pages_list_expected_columns(self) -> None:
        for kind, expected in [
            ("institute", "id, instabbr, instname, instdept, locality_id, comments"),
            ("observer", "uniqueid, name, initials, comments"),
            ("taxon", "id, taxon_id, rank_id, taxoname, E/F, exp, comments"),
            ("variable", "id, Label, Name, Laterali_id, datatype_id, paired, Comments"),
        ]:
            response = self.client.get(f"/admin/upload/{kind}/")
            self.assertEqual(response.status_code, 200, kind)
            self.assertContains(response, expected)

    def test_observer_upload_shows_preview_then_applies(self) -> None:
        from django.core.files.uploadedfile import SimpleUploadedFile

        upload = SimpleUploadedFile(
            "observer.csv", _obs_csv("950,Someone New,SN,").encode(), "text/csv"
        )
        response = self.client.post("/admin/upload/observer/", {"csv_file": upload})
        self.assertEqual(response.status_code, 302)
        status = self.client.get(response["Location"])
        self.assertContains(status, "Observers to insert: 1")
        self.assertContains(status, "Observers to update: 0")
        self.assertContains(status, "Back up observer")
        done = self.client.post(
            response["Location"], {"action": "confirm"}, follow=True
        )
        self.assertContains(done, "Observers inserted: 1")
        with connection.cursor() as c:
            c.execute("SELECT researcher_name FROM observer WHERE id=950")
            self.assertEqual(c.fetchone()[0], "Someone New")

    def test_invalid_institute_upload_shows_errors_and_replacement_link(self) -> None:
        from django.core.files.uploadedfile import SimpleUploadedFile

        upload = SimpleUploadedFile(
            "inst.csv", _inst_csv(_inst_row(name="")).encode(), "text/csv"
        )
        response = self.client.post("/admin/upload/institute/", {"csv_file": upload})
        status = self.client.get(response["Location"])
        self.assertContains(status, "missing institute instname")
        self.assertContains(status, "Upload a replacement institute file")


class HeaderAliasTest(_NoForeignKeysTestCase):
    def test_taxon_accepts_new_and_old_fossil_header(self) -> None:
        for header in ("E/F", "ef"):
            text = (
                f"id,taxon_id,rank_id,taxoname,{header},exp,comments\n1,,6,A,F,false,\n"
            )
            self.assertEqual(
                _validate_simple_csv(_TAXON_UPLOAD, _path(text)), [], header
            )
        bad = "id,taxon_id,rank_id,taxoname,E/F,exp,comments\n1,,6,A,X,false,\n"
        self.assertTrue(_validate_simple_csv(_TAXON_UPLOAD, _path(bad)))

    def test_country_accepts_new_and_old_name_header(self) -> None:
        for header in ("ctryname", "country name"):
            text = f"uniqueid,{header},Comments\n950,Newland,\n"
            self.assertEqual(_validate_country_csv(_path(text)), [], header)
            self.assertEqual(
                _preview_country_counts(_path(text)),
                {"countries_insert": 1, "countries_update": 0},
                header,
            )


class LocalityCountryIdValidationTest(SimpleTestCase):
    HEADER = "id,locality_name,Loctype,cont,latitude,longitud,countryID,comments\n"

    def test_non_numeric_country_id_is_reported_with_row(self) -> None:
        text = self.HEADER + "1,Ok,,1,,,89,\n768,Voigtstedt,,1,,,`,\n"
        self.assertEqual(
            _validate_locality_csv(_path(text)),
            ["Row 3 (Voigtstedt): countryID '`' is not a number"],
        )

    def test_non_numeric_continent_is_reported(self) -> None:
        text = self.HEADER + "5,Place,,x,,,89,\n"
        self.assertEqual(
            _validate_locality_csv(_path(text)),
            ["Row 2 (Place): cont 'x' is not a number"],
        )

    def test_unnamed_row_falls_back_to_id(self) -> None:
        text = self.HEADER + "7,,,1,,,x,\n"
        self.assertIn(
            "Row 2 (id=7): countryID 'x' is not a number",
            _validate_locality_csv(_path(text)),
        )

    def test_numeric_and_blank_country_ids_pass(self) -> None:
        text = self.HEADER + "1,A,,1,,,89,\n2,B,,1,,,,\n"
        self.assertEqual(_validate_locality_csv(_path(text)), [])
