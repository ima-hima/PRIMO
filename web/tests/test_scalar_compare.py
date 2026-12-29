import tempfile

from django.db import connection

from web.scalar_compare import compare_scalar_data, normalise_value
from web.tests.test_teeth_replace import TeethDatabaseTestCase

SESSION_HEADER = (
    "id,observer_id,group_id,specimen_id,original_id,protocol_id,comments,"
    "filename,hypocode\n"
)
SCALAR_HEADER = "id,session_id,variable_id,value\n"


def _write(content: str) -> str:
    with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
        f.write(content)
        return f.name


class NormaliseValueTest(TeethDatabaseTestCase):
    def test_numbers_compare_as_numbers_and_text_as_text(self) -> None:
        self.assertEqual(normalise_value("6.30"), "6.3")
        self.assertEqual(normalise_value(" 5 "), "5")
        self.assertEqual(normalise_value("100"), "100")
        self.assertEqual(normalise_value("X"), "X")
        self.assertEqual(normalise_value("NaN"), "NaN")


class CompareTeethTest(TeethDatabaseTestCase):
    def db_session(
        self,
        id: int,
        specimen: int,
        values: dict[int, str],
        protocol: int = 5,
        comments: str = "",
    ) -> None:
        with connection.cursor() as c:
            c.execute(
                "INSERT INTO session (id, observer_id, specimen_id, protocol_id,"
                " comments, filename, group_id, original_id, updated_at)"
                " VALUES (%s, 9, %s, %s, %s, 'teeth', 2, 1, NOW())",
                [id, specimen, protocol, comments],
            )
            for n, (variable, value) in enumerate(values.items()):
                c.execute(
                    "INSERT INTO data_scalar (id, session_id, variable_id, value,"
                    " updated_at) VALUES (%s, %s, %s, %s, NOW())",
                    [id * 100 + n, id, variable, value],
                )

    def hypocode(self, specimen: int, hypocode: str) -> None:
        with connection.cursor() as c:
            c.execute(
                "UPDATE specimen SET hypocode=%s WHERE id=%s", [hypocode, specimen]
            )

    def compare(
        self,
        sessions: list[str],
        scalars: list[str],
        skipped: set[str] | None = None,
    ) -> dict:
        sess = _write(SESSION_HEADER + "".join(r + "\n" for r in sessions))
        scalar = _write(SCALAR_HEADER + "".join(r + "\n" for r in scalars))
        with connection.cursor() as cursor:
            return compare_scalar_data(
                cursor,
                sess,
                scalar,
                skipped or set(),
                "(filename IS NULL OR filename <> 'skull')",
            )

    def test_measurements_are_unchanged_updated_inserted_or_deleted(self) -> None:
        self.db_session(1, 100, {225: "1.1", 226: "2.2", 227: "3.3", 229: "X"})
        result = self.compare(
            ["1,9,2,100,1,5,,teeth,"],
            [
                "1,1,225,1.10",  # same number, written differently
                "2,1,226,9.9",  # a different value
                "3,1,228,4.4",  # new
                "4,1,229,X",  # same text
            ],  # 227 is gone
        )
        self.assertEqual(
            result["measurements"],
            {
                "unchanged": 2,
                "reassigned": 0,
                "updated": 1,
                "inserted": 1,
                "deleted": 1,
            },
        )
        self.assertEqual(result["specimens"]["updated"], 1)
        self.assertEqual(len(result["updated_specimens"]), 1)
        self.assertIn(
            "variable 226 (observer 9): 2.2 -> 9.9", result["updated_specimens"][0]
        )

    def variable(self, id: int, label: str) -> None:
        with connection.cursor() as c:
            c.execute(
                "INSERT INTO variable (id, label, variable_name, laterality_id,"
                " datatype_id) VALUES (%s, %s, 'A name', 1, 1)",
                [id, label],
            )

    def test_lists_name_the_specimens_and_variables(self) -> None:
        self.variable(226, "LM1AL")
        self.hypocode(100, "CGU 100")
        self.hypocode(101, "CGU 101")
        self.hypocode(102, "CGU 102")
        self.db_session(1, 100, {226: "2.2"})  # updated
        self.db_session(2, 101, {226: "5"})  # moved to another observer
        self.db_session(3, 102, {226: "3"})  # not in the file
        result = self.compare(
            [
                "1,9,2,100,1,5,,teeth,",
                "2,8,2,101,1,5,,teeth,",
                "3,9,2,103,1,5,,teeth,NEW 103",  # new, named by the file
            ],
            ["1,1,226,9.9", "2,2,226,5", "3,3,226,7"],
        )
        self.assertEqual(
            result["updated_specimens"],
            ["100 (CGU 100): variable 226 (LM1AL) (observer 9): 2.2 -> 9.9"],
        )
        self.assertEqual(
            result["reassigned_specimens"], ["101 (CGU 101): 1 measurement(s)"]
        )
        self.assertEqual(result["new_specimens"], ["103 (NEW 103)"])
        self.assertEqual(result["removed_specimens"], ["102 (CGU 102)"])

    def test_a_specimen_or_variable_without_a_name_is_just_its_id(self) -> None:
        self.db_session(1, 100, {226: "2.2"})
        result = self.compare(["1,9,2,100,1,5,,teeth,"], ["1,1,226,9.9"])
        self.assertEqual(
            result["updated_specimens"],
            ["100: variable 226 (observer 9): 2.2 -> 9.9"],
        )

    def test_specimens_are_unchanged_changed_new_or_removed(self) -> None:
        self.db_session(1, 100, {225: "1"})  # unchanged
        self.db_session(2, 101, {225: "2"})  # changed
        self.db_session(3, 102, {225: "3"})  # not in the file
        result = self.compare(
            [
                "1,9,2,100,1,5,,teeth,",
                "2,9,2,101,1,5,,teeth,",
                "3,9,2,103,1,5,,teeth,",  # new
            ],
            ["1,1,225,1", "2,2,225,5", "3,3,225,7"],
        )
        self.assertEqual(
            result["specimens"],
            {
                "unchanged": 1,
                "id_changes": 0,
                "updated": 1,
                "reassigned": 0,
                "new": 1,
                "removed": 1,
            },
        )

    def test_swapped_ids_are_updates_and_reported_as_a_swap(self) -> None:
        self.hypocode(100, "AAA")
        self.hypocode(101, "BBB")
        self.db_session(1, 100, {225: "1"})
        self.db_session(2, 101, {225: "2"})
        result = self.compare(
            ["1,9,2,100,1,5,,teeth,BBB", "2,9,2,101,1,5,,teeth,AAA"],
            ["1,1,225,2", "2,2,225,1"],
        )
        self.assertEqual(result["measurements"]["updated"], 2)
        self.assertEqual(result["measurements"]["inserted"], 0)
        self.assertEqual(result["measurements"]["deleted"], 0)
        self.assertEqual(result["specimens"]["updated"], 2)
        self.assertEqual(result["specimens"]["id_changes"], 2)
        self.assertEqual(len(result["swapped"]), 1)
        self.assertIn("100 and 101", result["swapped"][0])
        # The pair is listed once, not once per specimen.
        self.assertEqual(result["id_changes"], result["swapped"])

    def test_a_lone_hypocode_difference_is_a_mismatch_not_a_swap(self) -> None:
        self.hypocode(100, "AAA")
        self.db_session(1, 100, {225: "1"})
        result = self.compare(["1,9,2,100,1,5,,teeth,ZZZ"], ["1,1,225,1"])
        self.assertEqual(result["swapped"], [])
        self.assertEqual(len(result["id_changes"]), 1)
        self.assertIn("file says ZZZ, the database says AAA", result["id_changes"][0])

    def test_a_blank_hypocode_is_not_a_mismatch(self) -> None:
        self.hypocode(100, "AAA")
        self.db_session(1, 100, {225: "1"})
        result = self.compare(["1,9,2,100,1,5,,teeth,"], ["1,1,225,1"])
        self.assertEqual(result["id_changes"], [])

    def test_a_dropped_specimen_found_under_a_new_id_is_renumbered(self) -> None:
        self.hypocode(102, "CCC")
        self.db_session(1, 102, {225: "1"})
        result = self.compare(["1,9,2,103,1,5,,teeth,CCC"], ["1,1,225,1"])
        self.assertEqual(result["specimens"]["removed"], 1)
        self.assertEqual(result["specimens"]["new"], 1)
        self.assertEqual(result["id_changes"], ["102 (CCC) is in the file as 103."])
        self.assertEqual(result["specimens"]["id_changes"], 1)

    def test_repeated_values_under_one_key_are_counted_not_lost(self) -> None:
        self.db_session(1, 100, {225: "1"})
        with connection.cursor() as c:  # a second, identical measurement
            c.execute(
                "INSERT INTO data_scalar (id, session_id, variable_id, value,"
                " updated_at) VALUES (9999, 1, 225, '1', NOW())"
            )
        result = self.compare(["1,9,2,100,1,5,,teeth,"], ["1,1,225,1"])
        self.assertEqual(
            result["measurements"],
            {
                "unchanged": 1,
                "reassigned": 0,
                "updated": 0,
                "inserted": 0,
                "deleted": 1,
            },
        )

    def test_protocol_and_comment_changes_are_counted(self) -> None:
        self.db_session(1, 100, {225: "1"}, protocol=4, comments="a")
        self.db_session(2, 101, {225: "1"}, protocol=5, comments="b")
        result = self.compare(
            ["1,9,2,100,1,5,a,teeth,", "2,9,2,101,1,5,changed,teeth,"],
            ["1,1,225,1", "2,2,225,1"],
        )
        self.assertEqual(
            result["sessions"], {"protocol_changed": 1, "comments_changed": 1}
        )

    def test_skipped_sessions_are_left_out(self) -> None:
        result = self.compare(["1,9,2,999,1,5,,teeth,"], ["1,1,225,1"], skipped={"1"})
        self.assertEqual(result["specimens"]["new"], 0)
        self.assertEqual(result["measurements"]["inserted"], 0)

    def test_skull_data_is_ignored(self) -> None:
        with connection.cursor() as c:
            c.execute(
                "INSERT INTO session (id, observer_id, specimen_id, protocol_id,"
                " comments, filename, group_id, original_id, updated_at)"
                " VALUES (10324, 9, 100, 4, '', 'skull', 2, 1, NOW())"
            )
        result = self.compare([], [])
        self.assertEqual(result["specimens"]["removed"], 0)

    def test_same_values_under_another_observer_are_reassigned_not_replaced(
        self,
    ) -> None:
        self.db_session(1, 100, {225: "1", 226: "2"})  # observer 9
        result = self.compare(
            ["1,16,2,100,1,5,,teeth,"],  # now observer 16
            ["1,1,225,1", "2,1,226,5"],
        )
        self.assertEqual(
            result["measurements"],
            {
                "unchanged": 0,
                "reassigned": 1,
                "updated": 1,
                "inserted": 0,
                "deleted": 0,
            },
        )
        self.assertEqual(result["specimens"]["updated"], 1)
        self.assertEqual(result["specimens"]["reassigned"], 1)
        self.assertEqual(result["reassigned_specimens"], ["100: 1 measurement(s)"])
