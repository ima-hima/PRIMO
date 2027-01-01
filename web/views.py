import csv as csv_mod
import json
import re
import subprocess
import sys
import threading
import uuid
from csv import DictWriter
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from functools import wraps
from os import mkdir, path, remove
from typing import Any, Callable, Dict, List, Tuple, cast

from django.apps import apps
from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import (
    AbstractBaseUser,
    AnonymousUser,
    Group,
    User,
)
from django.core.files import File
from django.db import connection, transaction
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseForbidden,
)
from django.shortcuts import redirect, render
from django.utils.encoding import smart_str
from django.views.generic import TemplateView

from .forms import EmailForm, LoginForm
from .models import QueryWizardQuery
from .scalar_compare import compare_scalar_data

_SCRIPTS_PATH = path.join(path.dirname(path.dirname(path.abspath(__file__))), "scripts")
if _SCRIPTS_PATH not in sys.path:
    sys.path.insert(0, _SCRIPTS_PATH)
from csv_text import open_csv  # type: ignore[import-not-found]  # noqa: E402
from skull_numbers import (  # type: ignore[import-not-found]  # noqa: E402
    FIRST_SESSION_ID as _FIRST_SKULL_SESSION_ID,
)

# from django_stubs_ext.db.models import TypedModelMeta


class IndexView(TemplateView):
    template_name = "web/index.jinja"


def collate_metadata(
    request: HttpRequest,
    query_results: List[Dict[Any, Any]],
    directory_name: str,
    file_to_download: str,
) -> None:
    """
    Collate data returned from SQL query, render into csv, save csv to tmp
    directory. For scalar write all data. For 3D write only metadata.
    """
    output_file_name = path.join(
        settings.DOWNLOAD_ROOT,
        directory_name,
        file_to_download,
    )
    with open(
        output_file_name,
        "w",
        newline="",  # request.session['newline_char'] added a newline on each row
    ) as f:
        csv_file = File(f)
        meta_names = [
            m[0] for m in get_specimen_metadata(request.session["scalar_or_3d"])
        ]
        if request.session["scalar_or_3d"].lower() == "3d":
            meta_names.append("missing points (indexed by specimen starting at 1)")
            variable_names = []
        else:
            # variable_names = [ v[0] for v in request.session.keys() ]
            variable_names = request.session["variable_labels"]
        writer = DictWriter(
            csv_file, fieldnames=meta_names + variable_names, extrasaction="ignore"
        )

        # This so I can replace default header, i.e. fieldnames, with custom header.
        # Note to self: since I'm using DictWriter I don't have to worry about
        # the ordering of the header being different from the order of the subsequent
        # rows: it takes care of that.
        headers = {
            m[0]: m[1] for m in get_specimen_metadata(request.session["scalar_or_3d"])
        }
        headers.update({v: v for v in variable_names})
        writer.writerow(headers)

        if request.session["scalar_or_3d"].lower() == "3d":
            meta_names.append("missing points (indexed by specimen starting at 1)")
            rows = request.session["3d_metadata"]
        else:
            rows = tabulate_scalar(query_results, False)
        for row in rows:
            in_dict = {k: row[k] for k in row.keys()}
            if request.session["scalar_or_3d"].lower() == "3d":
                in_dict.update(
                    {"missing_pts": request.session["missing_pts"][row["specimen_id"]]}
                )
            writer.writerow(in_dict)


def stream_scalar_export(request: HttpRequest, output_file_name: str) -> None:
    """
    Run the (unbounded) scalar query and write the CSV directly as rows are
    fetched, instead of first collecting the full result set into a list
    (as collate_metadata/tabulate_scalar do). Rows are grouped into one CSV
    row per specimen as they arrive, relying on the query's
    `ORDER BY specimen_id` so a specimen's rows are never split across
    groups.
    """
    with connection.cursor() as variable_query:
        variable_query.execute(
            "SELECT label "
            "  FROM variable "
            " WHERE variable.id "
            "    IN %s "
            "ORDER BY label ASC;",
            [request.session["table_selections"]["variable"]],
        )
        request.session["variable_labels"] = [
            label[0] for label in variable_query.fetchall()
        ]

    sql_query = set_up_sql_query(True)
    params = [
        get_accessible_group_ids(request.user),
        request.session["table_selections"]["sex"],
        request.session["table_selections"]["fossil"],
        request.session["table_selections"]["taxon"],
        request.session["table_selections"]["variable"],
    ]

    meta_names = [m[0] for m in get_specimen_metadata("Scalar")]
    variable_names = request.session["variable_labels"]
    headers = {m[0]: m[1] for m in get_specimen_metadata("Scalar")}
    headers.update({v: v for v in variable_names})

    with open(output_file_name, "w", newline="") as f:
        writer = DictWriter(
            File(f), fieldnames=meta_names + variable_names, extrasaction="ignore"
        )
        writer.writerow(headers)

        with connection.cursor() as cursor:
            cursor.execute(sql_query, params)
            columns = [col[0] for col in cursor.description]
            current_specimen = None
            current_dict: Dict[str, str] | None = None
            for db_row in cursor:
                row = dict(zip(columns, db_row))
                if row["specimen_id"] != current_specimen:
                    if current_dict is not None:
                        writer.writerow(current_dict)
                    current_dict = init_query_table("Scalar", row)
                    current_specimen = row["specimen_id"]
                assert current_dict is not None
                current_dict[row["variable_label"]] = row["scalar_value"]
            if current_dict is not None:
                writer.writerow(current_dict)


# def concat_variable_list(myList):
#     """
#     Return myList as comma-separated string of values enclosed in parens.
#     """
#     return "(" + reduce((lambda b, c: b + str(c) + ","), myList, "")[:-1] + ")"


def build_tree_json(
    model_name: str, selected_ids: list[int]
) -> tuple[list[dict], dict[str, bool]]:
    """
    Build a nested tree structure and initial selection map for the React tree
    component. Returns (tree_data, selection) where tree_data is a list of root
    nodes and selection maps str(id) -> bool.
    """
    model = apps.get_model(app_label="web", model_name=model_name.capitalize())
    all_nodes = list(
        model.objects.values("id", "label", "parent_id", "expand_in_tree", "tree_root")
    )
    selected_set = set(selected_ids)

    node_map: dict[int, dict] = {
        n["id"]: {
            "id": n["id"],
            "label": n["label"],
            "expand_in_tree": bool(n["expand_in_tree"]),
            "children": [],
        }
        for n in all_nodes
    }

    roots: list[dict] = []
    for n in all_nodes:
        nid = n["id"]
        pid = n["parent_id"]
        if n.get("tree_root") or pid == nid:
            roots.append(node_map[nid])
        elif pid in node_map:
            node_map[pid]["children"].append(node_map[nid])

    selection = {str(n["id"]): n["id"] in selected_set for n in all_nodes}
    return roots, selection


def download(
    scalar_or_3d: str, directory_name: str, file_to_download: str
) -> HttpResponse:
    """
    Download one of csv, Morphologika, GRFND. File has been written to path
    before this is called.
    """
    # request.session[
    #     "page_title"
    # ] = f"PRIMO Download {scalar_or_3d} Data"
    if scalar_or_3d.lower() == "3d":
        filepath = path.join(settings.DOWNLOAD_ROOT, directory_name)
    else:
        filepath = path.join(settings.DOWNLOAD_ROOT, file_to_download)

    if path.exists(filepath):
        if scalar_or_3d.lower() == "3d":
            # Just as a reminer, -c is create a new file; -z is gzip it;
            # -f is filename; -C is move to the following directory first;
            # name at end is the directory to compress.
            # Using -C here to get rid of prefix of absolute file path.
            # So: tar -czf DOWNLOAD_ROOT/filename.tar.gz -C DOWNLOAD_ROOT directory_name
            # Files should be in directory_name, so that directory is
            # what needs to be compressed, meaning tar needs to operate from
            # DOWNLOAD_ROOT.
            subprocess.run(
                [
                    "tar",
                    "-czf",
                    path.join(
                        settings.DOWNLOAD_ROOT,
                        directory_name + ".tar.gz",
                    ),
                    "-C",
                    settings.DOWNLOAD_ROOT,
                    directory_name,
                ],
                check=False,
            )
            # We have to reset filepath here because now we've tarred it.
            filepath = path.join(settings.DOWNLOAD_ROOT, directory_name + ".tar.gz")
        with open(filepath, "rb") as fh:
            response = HttpResponse(fh.read(), content_type="text/csv")
            response["Content-Disposition"] = "inline; filename=%s" % smart_str(
                path.basename(file_to_download)
            )
            response["X-Sendfile"] = smart_str(filepath)
            return response
    raise Http404


def download_success(request: HttpRequest) -> HttpResponse:
    """TODO: Is this in use?"""
    request.session["page_title"] = "Download Success"
    return render(request, "web/download_success.jinja", {})


BACKUP_TABLES = {
    "specimen",
    "session",
    "data_scalar",
    "locality",
    "country",
    "institute",
    "observer",
    "taxon",
    "variable",
}
UPLOAD_TABLES = {"session", "data_scalar"}

# {restored_table: [(referencing_table, fk_col, id_col)]}
_RESTORE_FK_CHECKS: dict[str, list[tuple[str, str, str]]] = {
    "locality": [
        ("institute", "locality_id", "id"),
        ("specimen", "locality_id", "id"),
    ],
    "specimen": [("session", "specimen_id", "id")],
    "country": [("locality", "country_id", "id")],
    "session": [
        ("data_scalar", "session_id", "id"),
        ("data_3d", "session_id", "id"),
    ],
    "data_scalar": [],
    "institute": [("specimen", "institute_id", "id")],
    "observer": [("session", "observer_id", "id")],
    "taxon": [("specimen", "taxon_id", "id")],
    "variable": [
        ("data_scalar", "variable_id", "id"),
        ("data_3d", "variable_id", "id"),
        ("bodypart_variable", "variable_id", "id"),
    ],
}


def _check_orphans_after_restore(table: str) -> list[str]:
    """Return warning strings for any FK violations referencing the restored table."""
    warnings: list[str] = []
    checks = _RESTORE_FK_CHECKS.get(table, [])
    with connection.cursor() as cursor:
        for ref_table, fk_col, id_col in checks:
            cursor.execute(
                f"SELECT `{ref_table}`.id, `{ref_table}`.`{fk_col}` "
                f"FROM `{ref_table}` "
                f"LEFT JOIN `{table}` "
                f"ON `{ref_table}`.`{fk_col}` = `{table}`.`{id_col}` "
                f"WHERE `{ref_table}`.`{fk_col}` IS NOT NULL "
                f"AND `{table}`.`{id_col}` IS NULL"
            )
            rows = cursor.fetchall()
            if rows:
                missing = sorted({r[1] for r in rows})
                ids = ", ".join(str(i) for i in missing[:20])
                suffix = " (first 20)" if len(missing) > 20 else ""
                warnings.append(
                    f"{len(rows)} row(s) in {ref_table} reference"
                    f" missing {table} IDs{suffix}: {ids}"
                )
    return warnings


def _get_backups() -> dict[str, list[tuple[str, str]]]:
    """Return {base_table: [(backup_name, label), ...]} sorted newest-first."""
    pattern = re.compile(r"^(.+)_(\d{8})_(\d{4})$")
    with connection.cursor() as cursor:
        cursor.execute("SHOW TABLES")
        all_tables = [row[0] for row in cursor.fetchall()]
    backups: dict[str, list[tuple[str, str]]] = {t: [] for t in sorted(BACKUP_TABLES)}
    for name in all_tables:
        m = pattern.match(name)
        if m and m.group(1) in BACKUP_TABLES:
            try:
                dt = datetime.strptime(f"{m.group(2)}_{m.group(3)}", "%Y%m%d_%H%M")
                label = dt.strftime("%-d %B %Y, %H:%M").replace(
                    dt.strftime("%-d"), _ordinal(dt.day), 1
                )
            except ValueError:
                label = name
            backups[m.group(1)].append((name, label))
    for pairs in backups.values():
        pairs.sort(key=lambda x: x[0], reverse=True)
    return backups


def _ordinal(n: int) -> str:
    suffix = (
        "th" if 11 <= n % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    )
    return f"{n}{suffix}"


@staff_member_required
def delete_backup(request: HttpRequest) -> HttpResponse:
    message = None
    message_class = "success"
    confirm_backup = None
    confirm_table = None
    confirm_label = None

    if request.method == "POST":
        backup_name = request.POST.get("backup", "")

        m = re.match(r"^(.+)_\d{8}_\d{4}$", backup_name)
        if not m or m.group(1) not in BACKUP_TABLES:
            message = f"Invalid backup: {backup_name}"
            message_class = "errornote"
        elif request.POST.get("confirmed") == "1":
            try:
                with connection.cursor() as cursor:
                    cursor.execute(f"DROP TABLE `{backup_name}`")
                message = f"Deleted backup: {backup_name}"
            except Exception as e:
                message = f"Delete failed: {e}"
                message_class = "errornote"
        else:
            confirm_backup = backup_name
            confirm_table = m.group(1)
            try:
                dt = datetime.strptime(
                    backup_name[len(confirm_table) + 1 :], "%Y%m%d_%H%M"
                )
                confirm_label = dt.strftime("%-d %B %Y, %H:%M").replace(
                    dt.strftime("%-d"), _ordinal(dt.day), 1
                )
            except ValueError:
                confirm_label = backup_name

    return render(
        request,
        "admin/restore.html",
        {
            "message": message,
            "message_class": message_class,
            "title": "Restore / Delete Backups",
            "backups": _get_backups(),
            "confirm_backup": confirm_backup,
            "confirm_table": confirm_table if confirm_backup else None,
            "confirm_label": confirm_label,
            "confirm_action": "delete",
        },
    )


@staff_member_required
def restore_table(request: HttpRequest) -> HttpResponse:
    message = None
    message_class = "success"
    confirm_backup = None
    confirm_table = None
    confirm_label = None

    if request.method == "POST":
        backup_name = request.POST.get("backup", "")

        m = re.match(r"^(.+)_\d{8}_\d{4}$", backup_name)
        if not m or m.group(1) not in BACKUP_TABLES:
            message = f"Invalid backup: {backup_name}"
            message_class = "errornote"
        elif request.POST.get("confirmed") == "1":
            table = m.group(1)
            try:
                with connection.cursor() as cursor:
                    # Old backups made with CREATE TABLE AS SELECT lack a PK.
                    # It must exist before the rename: MySQL checks the parent
                    # index of referencing FKs at rename time, even with
                    # FOREIGN_KEY_CHECKS=0.
                    cursor.execute(
                        "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS"
                        " WHERE TABLE_SCHEMA = DATABASE()"
                        f" AND TABLE_NAME = '{backup_name}'"
                        " AND CONSTRAINT_TYPE = 'PRIMARY KEY'"
                    )
                    if cursor.fetchone()[0] == 0:
                        cursor.execute(
                            f"ALTER TABLE `{backup_name}` ADD PRIMARY KEY (id)"
                        )
                    cursor.execute("SET FOREIGN_KEY_CHECKS=0")
                    cursor.execute(f"DROP TABLE IF EXISTS `{table}`")
                    cursor.execute(f"RENAME TABLE `{backup_name}` TO `{table}`")
                    cursor.execute("SET FOREIGN_KEY_CHECKS=1")
                orphan_warnings = _check_orphans_after_restore(table)
                if orphan_warnings:
                    message = (
                        f"Restored {backup_name} to {table},"
                        " but found orphaned references:\n" + "\n".join(orphan_warnings)
                    )
                    message_class = "errornote"
                else:
                    message = f"Restored {backup_name} to {table}"
            except Exception as e:
                message = f"Restore failed: {e}"
                message_class = "errornote"
        else:
            confirm_backup = backup_name
            confirm_table = m.group(1)
            try:
                dt = datetime.strptime(
                    backup_name[len(confirm_table) + 1 :], "%Y%m%d_%H%M"
                )
                confirm_label = dt.strftime("%-d %B %Y, %H:%M").replace(
                    dt.strftime("%-d"), _ordinal(dt.day), 1
                )
            except ValueError:
                confirm_label = backup_name

    return render(
        request,
        "admin/restore.html",
        {
            "message": message,
            "message_class": message_class,
            "title": "Restore Table",
            "backups": _get_backups(),
            "confirm_backup": confirm_backup,
            "confirm_table": confirm_table,
            "confirm_label": confirm_label,
            "confirm_action": "restore",
        },
    )


def _is_empty_row(row: dict) -> bool:
    return not any(v.strip() for v in row.values() if isinstance(v, str))


_SCRIPTS_DIR = path.join(path.dirname(path.dirname(path.abspath(__file__))), "scripts")


def _job_path(job_id: str) -> str:
    return path.join(settings.DOWNLOAD_ROOT, f".job_{job_id}.json")


def _write_job(job_id: str, data: Dict[str, Any]) -> None:
    with open(_job_path(job_id), "w") as f:
        json.dump(data, f)


def _read_job(job_id: str) -> Dict[str, Any] | None:
    try:
        with open(_job_path(job_id)) as f:
            return json.load(f)  # type: ignore[no-any-return]
    except OSError:
        return None


def _query_existing_ids(
    cursor: Any, table: str, ids: list[str], batch: int = 500
) -> set[str]:
    """Return the subset of ids that already exist in table."""
    existing: set[str] = set()
    for i in range(0, len(ids), batch):
        chunk = ids[i : i + batch]
        fmt = ",".join(["%s"] * len(chunk))
        cursor.execute(f"SELECT id FROM `{table}` WHERE id IN ({fmt})", chunk)
        existing.update(str(r[0]) for r in cursor.fetchall())
    return existing


def _find_missing_specimens(
    cursor: Any, sess_rows: list[dict]
) -> tuple[list[str], set[str]]:
    """
    Return (missing_specimen_ids, skipped_session_ids).
    missing_specimen_ids: specimen IDs referenced by sess_rows not in DB.
    skipped_session_ids: session IDs whose specimen is missing.
    """
    all_specimen_ids = list({row["specimen_id"] for row in sess_rows})
    if not all_specimen_ids:
        return [], set()
    found = _query_existing_ids(cursor, "specimen", all_specimen_ids)
    missing = sorted(
        {sid for sid in all_specimen_ids if sid not in found},
        key=lambda x: int(x),
    )
    skipped = {row["id"] for row in sess_rows if row["specimen_id"] in missing}
    return missing, skipped


@dataclass(frozen=True)
class _ScalarData:
    """
    A kind of measurement data that is replaced as a whole by each upload.
    Both kinds share the session and data_scalar tables.
    """

    kind: str  # Job kind.
    noun: str  # "tooth data"
    file_noun: str  # "teeth file"
    url: str
    title: str
    script: str
    script_flag: str
    sessions: str  # SQL picking out this kind's sessions.
    # SQL for measurements whose session is gone but that would attach to one of
    # this kind's new sessions.
    orphans: str
    error_file: str = ""  # Where the script writes errors, if not to stdout.

    @property
    def scalars(self) -> str:
        return (
            f"session_id IS NOT NULL AND (({self.orphans}) OR "
            f"session_id IN (SELECT id FROM session WHERE {self.sessions}))"
        )


_TOOTH = _ScalarData(
    kind="teeth",
    noun="tooth",
    file_noun="teeth",
    url="/admin/upload/",
    title="Upload Teeth CSV",
    script="create_teeth_scalar.py",
    script_flag="--teeth",
    sessions="(filename IS NULL OR filename <> 'skull')",
    orphans="session_id NOT IN (SELECT id FROM session)",
    error_file="teeth_scalar_errors.txt",
)
_SKULL = _ScalarData(
    kind="skull",
    noun="skull",
    file_noun="skull",
    url="/admin/upload/skull/",
    title="Upload Skull CSV",
    script="create_skull_scalar.py",
    script_flag="--skull",
    sessions="filename = 'skull'",
    orphans=(
        f"session_id >= {_FIRST_SKULL_SESSION_ID} "
        "AND session_id NOT IN (SELECT id FROM session)"
    ),
)
_SCALAR_DATA = {data.kind: data for data in (_TOOTH, _SKULL)}


def _preview_counts_via_db(
    cursor: Any,
    table: str,
    compare_cols: list[str],
    csv_rows: list[dict],
    batch: int = 500,
    zero_is_none: tuple[str, ...] = (),
    numeric_cols: tuple[str, ...] = (),
    rounded_cols: dict[str, int] | None = None,
    name_col: str | None = None,
    details: list[str] | None = None,
) -> tuple[int, int]:
    """
    Count true inserts and actual-change updates by comparing CSV rows against
    the DB in batches.  Fetches DB rows and compares in Python to avoid
    MySQL type-coercion surprises.  Columns in numeric_cols compare as numbers,
    so 500 equals 500.00000.  Columns in rounded_cols (name -> decimal places)
    compare as numbers rounded to that many places.  Returns (inserts,
    updates).  If details is given, a line for each changed row, with its old
    and new values, is added to it.  name_col is the column that names a row;
    its value follows the id unless that column is itself what changed.
    """
    if not csv_rows:
        return 0, 0

    all_ids = [r["id"] for r in csv_rows]
    csv_by_id = {r["id"]: r for r in csv_rows}

    existing_ids: set[str] = set()
    for i in range(0, len(all_ids), batch):
        chunk = all_ids[i : i + batch]
        fmt = ",".join(["%s"] * len(chunk))
        cursor.execute(f"SELECT id FROM `{table}` WHERE id IN ({fmt})", chunk)
        existing_ids.update(str(r[0]) for r in cursor.fetchall())

    inserts = len(set(all_ids) - existing_ids)

    # Fetch existing rows and compare field-by-field in Python.
    updates = 0
    select_cols = ["id"] + compare_cols
    if name_col and name_col not in compare_cols:
        select_cols.append(name_col)
    col_sql = ", ".join(f"`{c}`" for c in select_cols)
    existing_list = list(existing_ids)
    for i in range(0, len(existing_list), batch):
        chunk = existing_list[i : i + batch]
        fmt = ",".join(["%s"] * len(chunk))
        cursor.execute(f"SELECT {col_sql} FROM `{table}` WHERE id IN ({fmt})", chunk)
        cols = [d[0] for d in cursor.description]
        for db_row in cursor.fetchall():
            db = dict(zip(cols, db_row))
            csv = csv_by_id[str(db["id"])]
            changes = []
            changed_cols = []
            for col in compare_cols:
                db_val = "" if db[col] is None else str(db[col]).strip()
                if col in zero_is_none and db_val == "0":
                    db_val = ""
                csv_val = (csv.get(col) or "").strip()
                if col in numeric_cols and db_val and csv_val:
                    try:
                        if Decimal(db_val) == Decimal(csv_val):
                            continue
                    except InvalidOperation:
                        pass
                if col in (rounded_cols or {}) and db_val and csv_val:
                    places = (rounded_cols or {})[col]
                    try:
                        if round(float(db_val), places) == round(
                            float(csv_val), places
                        ):
                            continue
                    except ValueError:
                        pass
                if db_val != csv_val:
                    changed_cols.append(col)
                    changes.append(f"{col} {db_val[:60]!r} -> {csv_val[:60]!r}")
            if changes:
                updates += 1
                if details is not None:
                    name = str(db.get(name_col) or "").strip() if name_col else ""
                    who = str(db["id"])
                    if name and name_col not in changed_cols:
                        who += f" ({name[:40]})"
                    details.append(f"{who}: " + "; ".join(changes))

    if details is not None:
        details.sort(key=lambda line: int(line.split(" ", 1)[0].rstrip(":")))
    return inserts, updates


def _preview_reload_counts(
    sess_path: str, scalar_path: str, data: _ScalarData = _TOOTH
) -> tuple[dict[str, int], list[str], list[str], list[str]]:
    """
    Count what an upload of this kind of data _would_ delete and insert, without
    touching the DB.
    Returns (preview_counts, missing_specimen_ids, skipped_session_ids,
    dropped_specimen_ids). Dropped specimens have such sessions in the database
    but none in the file.
    """
    with connection.cursor() as cursor:
        with open(sess_path, newline="") as f:
            all_sess_rows = list(csv_mod.DictReader(f))
        missing, skipped_set = _find_missing_specimens(cursor, all_sess_rows)
        with open(scalar_path, newline="") as f:
            scalar_count = sum(
                1 for r in csv_mod.DictReader(f) if r["session_id"] not in skipped_set
            )
        cursor.execute(f"SELECT COUNT(*) FROM session WHERE {data.sessions}")
        sessions_delete = cursor.fetchone()[0]
        cursor.execute(
            f"SELECT COUNT(DISTINCT specimen_id) FROM session WHERE {data.sessions}"
        )
        specimens_delete = cursor.fetchone()[0]
        cursor.execute(f"SELECT COUNT(*) FROM data_scalar WHERE {data.scalars}")
        scalars_delete = cursor.fetchone()[0]
        cursor.execute(
            "SELECT DISTINCT specimen_id FROM session "
            f"WHERE {data.sessions} AND specimen_id IS NOT NULL"
        )
        in_file = {r["specimen_id"] for r in all_sess_rows}
        dropped = sorted(
            (str(r[0]) for r in cursor.fetchall() if str(r[0]) not in in_file),
            key=int,
        )
        cursor.execute("SELECT id, hypocode FROM specimen")
        db_hypo = {str(i): (h or "").strip() for i, h in cursor.fetchall()}
        file_hypo = {
            r["specimen_id"]: r.get("hypocode", "").strip() for r in all_sess_rows
        }
        missing = [f"{i} ({file_hypo[i]})" if file_hypo.get(i) else i for i in missing]
        dropped = [
            (
                f"{i} ({db_hypo[i]})"
                if db_hypo.get(i)
                else i if i in db_hypo else f"{i} (no specimen record)"
            )
            for i in dropped
        ]
    return (
        {
            "sessions_delete": sessions_delete,
            "reload_specimens_delete": specimens_delete,
            "reload_specimens_insert": len(
                {r["specimen_id"] for r in all_sess_rows if r["id"] not in skipped_set}
            ),
            "scalars_delete": scalars_delete,
            "sessions_insert": len(all_sess_rows) - len(skipped_set),
            "scalars_insert": scalar_count,
        },
        missing,
        list(skipped_set),
        dropped,
    )


def _preview_specimen_counts(
    specimen_path: str, details: list[str] | None = None
) -> dict[str, int]:
    """Count what _would_ be inserted/updated for specimens without touching the DB."""

    compare_cols = [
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
    with open(specimen_path, newline="") as f:
        csv_rows = list(csv_mod.DictReader(f))
    with connection.cursor() as cursor:
        inserts, updates = _preview_counts_via_db(
            cursor,
            "specimen",
            compare_cols,
            csv_rows,
            numeric_cols=("mass",),
            name_col="hypocode",
            details=details,
        )
    return {"specimens_insert": inserts, "specimens_update": updates}


# MySQL errors about a bad value in one column, by error number.
# The text of each is "<description> for column 'name' at row N".
_COLUMN_VALUE_ERRORS = {
    1048: "is missing",  # Column cannot be null
    1264: "is out of range",
    1265: "has a value that is not allowed",  # Data truncated
    1366: "is blank or not valid",  # Incorrect integer/decimal/... value
    1406: "is too long",  # Data too long
}


def _format_db_error(
    e: Exception, row: dict, headers: dict[str, str] | None = None
) -> str:
    """
    Turn a database error into a sentence about the row that caused it.
    headers maps database column names to the CSV headers holding their
    values, when the two differ. Errors it doesn't know are returned as is.
    """
    msg = str(e)
    headers = headers or {}
    fk_col = re.search(r"FOREIGN KEY \(`(\w+)`\)", msg)
    ref_table = re.search(r"REFERENCES `(\w+)`", msg)
    if fk_col and ref_table:
        col = fk_col.group(1)
        table = ref_table.group(1)
        val = row.get(headers.get(col, col), "?")
        return f"No {table} with id {val} exists."

    code = e.args[0] if e.args and isinstance(e.args[0], int) else None
    column = re.search(r"column '(\w+)'", msg, re.IGNORECASE)
    if code in _COLUMN_VALUE_ERRORS and column:
        col = column.group(1)
        return f"{headers.get(col, col)} {_COLUMN_VALUE_ERRORS[code]}."
    return msg


_INSERT_CHUNK = 2000


def _blank_to_none(value: str) -> str | None:
    return value if value != "" else None


def _reference_errors(sess_path: str, scalar_path: str) -> list[str]:
    """Report observers, protocols, originals or variables the database lacks."""
    with open(sess_path, newline="") as f:
        sess_rows = list(csv_mod.DictReader(f))
    with open(scalar_path, newline="") as f:
        variable_ids = {r["variable_id"] for r in csv_mod.DictReader(f)}
    errors: list[str] = []
    with connection.cursor() as cursor:
        for column, table in (
            ("observer_id", "observer"),
            ("protocol_id", "protocol"),
            ("original_id", "original"),
        ):
            used = {r[column] for r in sess_rows if r[column]}
            for missing_id in sorted(
                used - _query_existing_ids(cursor, table, sorted(used)), key=int
            ):
                specimens = sorted(
                    {r["specimen_id"] for r in sess_rows if r[column] == missing_id},
                    key=int,
                )[:5]
                errors.append(
                    f"No {table} with id {missing_id} exists "
                    f"(specimen {', '.join(specimens)})."
                )
        missing_variables = variable_ids - _query_existing_ids(
            cursor, "variable", sorted(variable_ids)
        )
        for missing_id in sorted(missing_variables, key=int):
            errors.append(f"No variable with id {missing_id} exists.")
    return errors


def _unexplained_estimates(sess_path: str, scalar_path: str) -> list[str]:
    """
    A value ending in "e" is an estimate, and the session's comment should say
    so, as in "BIPG est 75". Return a warning for each one it doesn't.
    """
    with open(sess_path, newline="") as f:
        sessions = {r["id"]: r for r in csv_mod.DictReader(f)}
    with open(scalar_path, newline="") as f:
        estimates = [r for r in csv_mod.DictReader(f) if r["value"].endswith("e")]
    if not estimates:
        return []
    with connection.cursor() as cursor:
        cursor.execute("SELECT id, label FROM variable")
        labels = {str(i): label for i, label in cursor.fetchall()}
    warnings: list[str] = []
    for r in estimates:
        session = sessions[r["session_id"]]
        label = labels.get(r["variable_id"]) or f"variable {r['variable_id']}"
        number = r["value"][:-1].strip()
        said = (
            rf"(?<![A-Za-z0-9]){re.escape(label)}\s*est\.?\s*"
            rf"{re.escape(number)}(?!\.?\d)"
        )
        if not re.search(said, session["comments"], re.IGNORECASE):
            warnings.append(
                f"Specimen {session['specimen_id']}: {label} is '{r['value']}'; "
                f"the comment doesn't say '{label} est {number}'."
            )
    return warnings


def _insert_in_chunks(cursor: Any, sql: str, params: list[tuple]) -> None:
    for i in range(0, len(params), _INSERT_CHUNK):
        cursor.executemany(sql, params[i : i + _INSERT_CHUNK])


def _replace_scalar_data(
    sess_path: str,
    scalar_path: str,
    skipped_session_ids: set[str],
    data: _ScalarData = _TOOTH,
) -> tuple[list[str], dict[str, int]]:
    """
    Replace all sessions and measurements of one kind with the CSVs' contents.

    The other kind of data is left alone. Everything happens in
    one transaction, so any error leaves the database exactly as it was.
    skipped_session_ids: sessions to leave out (their specimen is missing).
    Returns (errors, counts).
    """
    counts = {
        "sessions_deleted": 0,
        "reload_specimens_deleted": 0,
        "reload_specimens_inserted": 0,
        "scalars_deleted": 0,
        "sessions_inserted": 0,
        "scalars_inserted": 0,
    }
    with open(sess_path, newline="") as f:
        sess_rows = [
            r for r in csv_mod.DictReader(f) if r["id"] not in skipped_session_ids
        ]
    with open(scalar_path, newline="") as f:
        scalar_rows = [
            r
            for r in csv_mod.DictReader(f)
            if r["session_id"] not in skipped_session_ids
        ]
    try:
        sess_params = [
            (
                int(r["id"]),
                _blank_to_none(r["observer_id"]),
                r["specimen_id"],
                _blank_to_none(r["protocol_id"]),
                r["comments"],
                r["filename"],
                _blank_to_none(r["group_id"]),
                _blank_to_none(r["original_id"]),
            )
            for r in sess_rows
        ]
        scalar_params = [
            (int(r["id"]), r["session_id"], r["variable_id"], r["value"])
            for r in scalar_rows
        ]
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "SELECT COUNT(DISTINCT specimen_id) FROM session "
                f"WHERE {data.sessions}"
            )
            counts["reload_specimens_deleted"] = cursor.fetchone()[0]
            cursor.execute(f"DELETE FROM data_scalar WHERE {data.scalars}")
            counts["scalars_deleted"] = cursor.rowcount
            cursor.execute(f"DELETE FROM session WHERE {data.sessions}")
            counts["sessions_deleted"] = cursor.rowcount
            for table, params, what in (
                ("session", sess_params, "sessions"),
                ("data_scalar", scalar_params, "measurements"),
            ):
                if not params:
                    continue
                new_ids = [p[0] for p in params]
                cursor.execute(
                    f"SELECT MIN(id) FROM {table} WHERE id BETWEEN %s AND %s",
                    [min(new_ids), max(new_ids)],
                )
                taken = cursor.fetchone()[0]
                if taken is not None:
                    raise ValueError(
                        f"There are too many {data.noun} {what}: their numbers would "
                        f"reach {taken}, which other data already uses."
                    )
            _insert_in_chunks(
                cursor,
                "INSERT INTO session (id, observer_id, specimen_id, protocol_id,"
                " comments, filename, group_id, original_id, updated_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW())",
                sess_params,
            )
            counts["sessions_inserted"] = len(sess_params)
            counts["reload_specimens_inserted"] = len({p[2] for p in sess_params})
            _insert_in_chunks(
                cursor,
                "INSERT INTO data_scalar (id, session_id, variable_id, value,"
                " updated_at) VALUES (%s, %s, %s, %s, NOW())",
                scalar_params,
            )
            counts["scalars_inserted"] = len(scalar_params)
    except Exception as e:
        return [f"Nothing was changed. {_format_db_error(e, {})}"], {
            k: 0 for k in counts
        }
    return [], counts


def _all_or_nothing(
    upsert: Callable[..., tuple[list[str], dict[str, int]]],
) -> Callable[..., tuple[list[str], dict[str, int]]]:
    """
    Run an upsert in one transaction. Rows that fail are reported as errors,
    and if there are any the whole file is rolled back and the counts are zero.
    """

    @wraps(upsert)
    def wrapper(*args: Any, **kwargs: Any) -> tuple[list[str], dict[str, int]]:
        with transaction.atomic():
            errors, counts = upsert(*args, **kwargs)
            if errors:
                transaction.set_rollback(True)
                counts = {key: 0 for key in counts}
        return errors, counts

    return wrapper


@_all_or_nothing
def _upsert_specimen_data(
    specimen_path: str,
) -> tuple[list[str], dict[str, int]]:
    """
    Upsert specimen CSV into the database.
    CSV columns: id, hypocode, taxon_id, institute_id, catalog_number,
                 mass, locality_id, sex_id, fossil_id, captive_id,
                 taxonomic_type_id, comments
    """

    errors: list[str] = []
    counts = {"specimens_inserted": 0, "specimens_updated": 0}

    with connection.cursor() as cursor:
        with open(specimen_path, newline="") as f:
            rows = list(csv_mod.DictReader(f))

        all_ids = [r["id"] for r in rows]
        existing_ids: set[str] = set()
        batch = 500
        for i in range(0, len(all_ids), batch):
            chunk = all_ids[i : i + batch]
            fmt = ",".join(["%s"] * len(chunk))
            cursor.execute(f"SELECT id FROM specimen WHERE id IN ({fmt})", chunk)
            existing_ids.update(str(r[0]) for r in cursor.fetchall())

        for row in rows:
            row_id = row["id"]
            try:
                with transaction.atomic():
                    cursor.execute(
                        """
                        INSERT INTO specimen
                            (id, hypocode, taxon_id, institute_id, catalog_number,
                             mass, locality_id, sex_id, fossil_id, captive_id,
                             taxonomic_type_id, comments, updated_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
                        ON DUPLICATE KEY UPDATE
                            -- First, so it compares the old values.
                            updated_at = IF(
                                NOT (hypocode <=> VALUES(hypocode)) OR
                                NOT (taxon_id <=> VALUES(taxon_id)) OR
                                NOT (institute_id <=> VALUES(institute_id)) OR
                                NOT (catalog_number <=> VALUES(catalog_number)) OR
                                NOT (mass <=> VALUES(mass)) OR
                                NOT (locality_id <=> VALUES(locality_id)) OR
                                NOT (sex_id <=> VALUES(sex_id)) OR
                                NOT (fossil_id <=> VALUES(fossil_id)) OR
                                NOT (captive_id <=> VALUES(captive_id)) OR
                                NOT (taxonomic_type_id <=> VALUES(taxonomic_type_id)) OR
                                NOT (comments <=> VALUES(comments)),
                                NOW(), updated_at
                            ),
                            hypocode = VALUES(hypocode),
                            taxon_id = VALUES(taxon_id),
                            institute_id = VALUES(institute_id),
                            catalog_number = VALUES(catalog_number),
                            mass = VALUES(mass),
                            locality_id = VALUES(locality_id),
                            sex_id = VALUES(sex_id),
                            fossil_id = VALUES(fossil_id),
                            captive_id = VALUES(captive_id),
                            taxonomic_type_id = VALUES(taxonomic_type_id),
                            comments = VALUES(comments)
                        """,
                        [
                            row_id,
                            row["hypocode"],
                            row["taxon_id"],
                            row["institute_id"],
                            row["catalog_number"],
                            row["mass"],
                            row["locality_id"],
                            row["sex_id"],
                            row["fossil_id"],
                            row["captive_id"],
                            row["taxonomic_type_id"],
                            row["comments"],
                        ],
                    )
                    rc = cursor.rowcount
                if row_id not in existing_ids:
                    counts["specimens_inserted"] += 1
                elif rc == 2:
                    counts["specimens_updated"] += 1
            except Exception as e:
                errors.append(
                    f"Failed to insert specimen {row_id}: "
                    f"{_format_db_error(e, row)}"
                )

    return errors, counts


def _run_specimen_script(job_id: str, csv_path: str, filename: str) -> None:
    script = path.join(_SCRIPTS_DIR, "process_specimen_csv.py")
    out_path = csv_path + ".specimen.csv"
    try:
        result = subprocess.run(
            ["python", script, "--in", csv_path, "--out", out_path],
            capture_output=True,
            text=True,
            cwd=_SCRIPTS_DIR,
        )
        # stdout carries the "N specimens written" summary; only stderr has errors.
        error_lines = [line for line in result.stderr.splitlines() if line.strip()]
        if result.returncode != 0 or error_lines:
            _write_job(
                job_id,
                {
                    "done": True,
                    "success": False,
                    "errors": error_lines,
                    "filename": filename,
                    "kind": "specimen",
                },
            )
            for p in (csv_path, out_path):
                try:
                    remove(p)
                except OSError:
                    pass
            return
        changed_rows: list[str] = []
        preview = _preview_specimen_counts(out_path, changed_rows)
        _write_job(
            job_id,
            {
                "done": True,
                "success": True,
                "errors": [],
                "preview": preview,
                "changed_rows": changed_rows,
                "specimen_path": out_path,
                "filename": filename,
                "kind": "specimen",
            },
        )
        try:
            remove(csv_path)
        except OSError:
            pass
    except Exception as e:
        _write_job(
            job_id,
            {
                "done": True,
                "success": False,
                "errors": [str(e)],
                "filename": filename,
                "kind": "specimen",
            },
        )
        for p in (csv_path, out_path):
            try:
                remove(p)
            except OSError:
                pass


def _run_script(
    job_id: str,
    table: str,
    csv_path: str,
    filename: str,
    data: _ScalarData = _TOOTH,
) -> None:
    script = path.join(_SCRIPTS_DIR, data.script)
    about = {
        "kind": data.kind,
        "data_noun": data.noun,
        "noun": data.file_noun,
        "upload_url": data.url,
    }
    sess_path = csv_path + ".sess.csv"
    scalar_path = csv_path + ".scalar.csv"
    error_file = (
        path.join(_SCRIPTS_DIR, "csvs", data.error_file) if data.error_file else ""
    )
    try:
        result = subprocess.run(
            [
                "python",
                script,
                data.script_flag,
                csv_path,
                "--sess",
                sess_path,
                "--scalar",
                scalar_path,
            ],
            capture_output=True,
            text=True,
            cwd=_SCRIPTS_DIR,
        )
        lines = (result.stdout + result.stderr).splitlines()
        try:
            with open(error_file) as ef:
                lines += ef.read().splitlines()
        except OSError:
            pass
        error_lines = [line for line in lines if line.strip()]
        if result.returncode != 0 or error_lines:
            _write_job(
                job_id,
                {
                    "done": True,
                    "success": False,
                    "errors": error_lines,
                    "filename": filename,
                    **about,
                },
            )
            for p in (csv_path, sess_path, scalar_path):
                try:
                    remove(p)
                except OSError:
                    pass
            return
        reference_errors = _reference_errors(sess_path, scalar_path)
        if reference_errors:
            _write_job(
                job_id,
                {
                    "done": True,
                    "success": False,
                    "errors": reference_errors,
                    "filename": filename,
                    **about,
                },
            )
            for p in (csv_path, sess_path, scalar_path):
                try:
                    remove(p)
                except OSError:
                    pass
            return
        preview, missing, skipped, dropped = _preview_reload_counts(
            sess_path, scalar_path, data
        )
        with connection.cursor() as cursor:
            comparison = compare_scalar_data(
                cursor, sess_path, scalar_path, set(skipped), data.sessions
            )
        _write_job(
            job_id,
            {
                "done": True,
                "success": True,
                "errors": [],
                "preview": preview,
                "missing_specimens": missing,
                "total_missing": len(missing),
                "skipped_session_ids": skipped,
                "dropped_specimens": dropped,
                "total_dropped": len(dropped),
                "comparison": comparison,
                "estimate_warnings": _unexplained_estimates(sess_path, scalar_path),
                "sess_path": sess_path,
                "scalar_path": scalar_path,
                "filename": filename,
                **about,
            },
        )
        for p in (csv_path, error_file):
            try:
                remove(p)
            except OSError:
                pass
    except Exception as e:
        _write_job(
            job_id,
            {
                "done": True,
                "success": False,
                "errors": [str(e)],
                "filename": filename,
                **about,
            },
        )
        for p in (csv_path, sess_path, scalar_path):
            try:
                remove(p)
            except OSError:
                pass


def _validate_locality_csv(csv_path: str) -> list[str]:
    errors: list[str] = []
    seen_ids: set[str] = set()
    dup_ids: set[str] = set()

    with open_csv(csv_path) as f:
        for i, row in enumerate(csv_mod.DictReader(f), start=2):
            if _is_empty_row(row):
                continue
            row_id = row.get("id", "").strip()
            name = row.get("locality_name", "").strip()
            if not row_id:
                errors.append(f"Row {i}: missing id")
                continue
            if not name:
                errors.append(f"Row {i} (id={row_id}): missing locality_name")
            for header in ("countryID", "cont"):
                value = (row.get(header) or "").strip()
                if value and not value.isdecimal():
                    errors.append(
                        f"Row {i} ({name or 'id=' + row_id}): "
                        f"{header} {value!r} is not a number"
                    )
            if row_id in seen_ids:
                if row_id not in dup_ids:
                    errors.append(f"Repeated locality id: {row_id}")
                    dup_ids.add(row_id)
            else:
                seen_ids.add(row_id)

    return errors


def _preview_locality_counts(
    csv_path: str, details: list[str] | None = None
) -> dict[str, int]:
    compare_cols = [
        "locality_name",
        "continent_id",
        "country_id",
        "latitude",
        "longitude",
        "comments",
    ]
    with open_csv(csv_path) as f:
        csv_rows = [
            {
                "id": r["id"],
                "locality_name": r.get("locality_name", ""),
                "continent_id": r.get("cont", ""),
                "country_id": r.get("countryID", ""),
                "latitude": r.get("latitude", ""),
                "longitude": r.get("longitud", ""),
                "comments": r.get("comments", ""),
            }
            for r in csv_mod.DictReader(f)
            if not _is_empty_row(r) and r.get("id", "").strip()
        ]
    with connection.cursor() as cursor:
        inserts, updates = _preview_counts_via_db(
            cursor,
            "locality",
            compare_cols,
            csv_rows,
            rounded_cols={"latitude": 4, "longitude": 4},
            name_col="locality_name",
            details=details,
        )
    return {"localities_insert": inserts, "localities_update": updates}


@_all_or_nothing
def _upsert_locality_data(csv_path: str) -> tuple[list[str], dict[str, int]]:
    errors: list[str] = []
    counts = {"localities_inserted": 0, "localities_updated": 0}

    with open_csv(csv_path) as f:
        csv_rows = [r for r in csv_mod.DictReader(f) if not _is_empty_row(r)]

    all_ids = [r["id"] for r in csv_rows if r.get("id", "").strip()]

    existing_ids: set[str] = set()
    batch = 500
    with connection.cursor() as cursor:
        for i in range(0, len(all_ids), batch):
            chunk = all_ids[i : i + batch]
            fmt = ",".join(["%s"] * len(chunk))
            cursor.execute(f"SELECT id FROM locality WHERE id IN ({fmt})", chunk)
            existing_ids.update(str(r[0]) for r in cursor.fetchall())

        for row in csv_rows:
            row_id = row.get("id", "").strip()
            if not row_id:
                continue
            try:
                with transaction.atomic():
                    cursor.execute(
                        """
                        INSERT INTO locality
                            (id, locality_name, continent_id, country_id,
                             latitude, longitude, comments)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        ON DUPLICATE KEY UPDATE
                            locality_name = VALUES(locality_name),
                            continent_id = VALUES(continent_id),
                            country_id = VALUES(country_id),
                            latitude = VALUES(latitude),
                            longitude = VALUES(longitude),
                            comments = IF(
                                COALESCE(comments, '') = ''
                                AND VALUES(comments) = '',
                                comments, VALUES(comments))
                        """,
                        [
                            row_id,
                            (row.get("locality_name") or "").strip(),
                            row.get("cont") or None,
                            row.get("countryID") or None,
                            row.get("latitude") or None,
                            row.get("longitud") or None,
                            (row.get("comments") or "").strip(),
                        ],
                    )
                    rc = cursor.rowcount
                if row_id not in existing_ids:
                    counts["localities_inserted"] += 1
                elif rc == 2:
                    counts["localities_updated"] += 1
            except Exception as e:
                friendly = _format_db_error(
                    e, row, {"country_id": "countryID", "continent_id": "cont"}
                )
                errors.append(f"Failed to insert locality {row_id}: {friendly}")

    return errors, counts


@staff_member_required
def upload_locality_csv(request: HttpRequest) -> HttpResponse:
    message = None
    message_class = "success"
    if request.method == "POST":
        csv_file = request.FILES.get("csv_file")
        if not csv_file:
            message = "No file selected."
            message_class = "errornote"
        elif not csv_file.name or not csv_file.name.endswith(".csv"):
            message = "File must be a CSV."
            message_class = "errornote"
        else:
            filename: str = csv_file.name
            tmp_path = path.join(settings.DOWNLOAD_ROOT, filename)
            try:
                with open(tmp_path, "wb") as f:
                    for chunk in csv_file.chunks():
                        f.write(chunk)
                validation_errors = _validate_locality_csv(tmp_path)
                job_id = str(uuid.uuid4())
                if validation_errors:
                    try:
                        remove(tmp_path)
                    except OSError:
                        pass
                    _write_job(
                        job_id,
                        {
                            "done": True,
                            "success": False,
                            "errors": validation_errors,
                            "filename": filename,
                            "kind": "locality",
                        },
                    )
                else:
                    changed_rows: list[str] = []
                    preview = _preview_locality_counts(tmp_path, changed_rows)
                    _write_job(
                        job_id,
                        {
                            "done": True,
                            "success": True,
                            "errors": [],
                            "preview": preview,
                            "changed_rows": changed_rows,
                            "locality_path": tmp_path,
                            "filename": filename,
                            "kind": "locality",
                        },
                    )
                return redirect(f"/admin/upload/status/{job_id}/")
            except Exception as e:
                message = f"Upload failed: {e}"
                message_class = "errornote"
    return render(
        request,
        "admin/upload_locality.html",
        {
            "message": message,
            "message_class": message_class,
            "title": "Upload Locality CSV",
        },
    )


def _validate_country_csv(csv_path: str) -> list[str]:
    errors: list[str] = []
    seen_ids: set[str] = set()
    dup_ids: set[str] = set()

    with open_csv(csv_path) as f:
        for i, row in enumerate(csv_mod.DictReader(f), start=2):
            if _is_empty_row(row):
                continue
            row_id = row.get("uniqueid", "").strip()
            name = (row.get("ctryname") or row.get("country name") or "").strip()
            if not row_id:
                errors.append(f"Row {i}: missing uniqueid")
                continue
            if not name:
                errors.append(f"Row {i} (id={row_id}): missing country name")
            if row_id in seen_ids:
                if row_id not in dup_ids:
                    errors.append(f"Repeated country id: {row_id}")
                    dup_ids.add(row_id)
            else:
                seen_ids.add(row_id)

    return errors


def _preview_country_counts(
    csv_path: str, details: list[str] | None = None
) -> dict[str, int]:
    with open_csv(csv_path) as f:
        csv_rows = [
            {
                "id": r["uniqueid"],
                "country_name": r.get("ctryname") or r.get("country name") or "",
                "comments": r.get("Comments", ""),
            }
            for r in csv_mod.DictReader(f)
            if not _is_empty_row(r) and r.get("uniqueid", "").strip()
        ]
    with connection.cursor() as cursor:
        inserts, updates = _preview_counts_via_db(
            cursor,
            "country",
            ["country_name", "comments"],
            csv_rows,
            name_col="country_name",
            details=details,
        )
    return {"countries_insert": inserts, "countries_update": updates}


@_all_or_nothing
def _upsert_country_data(csv_path: str) -> tuple[list[str], dict[str, int]]:
    errors: list[str] = []
    counts = {"countries_inserted": 0, "countries_updated": 0}

    with open_csv(csv_path) as f:
        csv_rows = [r for r in csv_mod.DictReader(f) if not _is_empty_row(r)]

    all_ids = [r["uniqueid"] for r in csv_rows if r.get("uniqueid", "").strip()]

    existing_ids: set[str] = set()
    batch = 500
    with connection.cursor() as cursor:
        for i in range(0, len(all_ids), batch):
            chunk = all_ids[i : i + batch]
            fmt = ",".join(["%s"] * len(chunk))
            cursor.execute(f"SELECT id FROM country WHERE id IN ({fmt})", chunk)
            existing_ids.update(str(r[0]) for r in cursor.fetchall())

        for row in csv_rows:
            row_id = row.get("uniqueid", "").strip()
            if not row_id:
                continue
            try:
                with transaction.atomic():
                    cursor.execute(
                        """
                        INSERT INTO country (id, country_name, comments)
                        VALUES (%s, %s, %s)
                        ON DUPLICATE KEY UPDATE
                            country_name = VALUES(country_name),
                            comments = IF(
                                COALESCE(comments, '') = ''
                                AND VALUES(comments) = '',
                                comments, VALUES(comments))
                        """,
                        [
                            row_id,
                            (
                                row.get("ctryname") or row.get("country name") or ""
                            ).strip(),
                            (row.get("Comments") or "").strip(),
                        ],
                    )
                    rc = cursor.rowcount
                if row_id not in existing_ids:
                    counts["countries_inserted"] += 1
                elif rc == 2:
                    counts["countries_updated"] += 1
            except Exception as e:
                errors.append(
                    f"Failed to insert country {row_id}: {_format_db_error(e, row)}"
                )

    return errors, counts


@staff_member_required
def upload_country_csv(request: HttpRequest) -> HttpResponse:
    message = None
    message_class = "success"
    if request.method == "POST":
        csv_file = request.FILES.get("csv_file")
        if not csv_file:
            message = "No file selected."
            message_class = "errornote"
        elif not csv_file.name or not csv_file.name.endswith(".csv"):
            message = "File must be a CSV."
            message_class = "errornote"
        else:
            filename: str = csv_file.name
            tmp_path = path.join(settings.DOWNLOAD_ROOT, filename)
            try:
                with open(tmp_path, "wb") as f:
                    for chunk in csv_file.chunks():
                        f.write(chunk)
                validation_errors = _validate_country_csv(tmp_path)
                job_id = str(uuid.uuid4())
                if validation_errors:
                    try:
                        remove(tmp_path)
                    except OSError:
                        pass
                    _write_job(
                        job_id,
                        {
                            "done": True,
                            "success": False,
                            "errors": validation_errors,
                            "filename": filename,
                            "kind": "country",
                        },
                    )
                else:
                    changed_rows: list[str] = []
                    preview = _preview_country_counts(tmp_path, changed_rows)
                    _write_job(
                        job_id,
                        {
                            "done": True,
                            "success": True,
                            "errors": [],
                            "preview": preview,
                            "changed_rows": changed_rows,
                            "country_path": tmp_path,
                            "filename": filename,
                            "kind": "country",
                        },
                    )
                return redirect(f"/admin/upload/status/{job_id}/")
            except Exception as e:
                message = f"Upload failed: {e}"
                message_class = "errornote"
    return render(
        request,
        "admin/upload_country.html",
        {
            "message": message,
            "message_class": message_class,
            "title": "Upload Country CSV",
        },
    )


@dataclass(frozen=True)
class _SimpleUpload:
    """
    How to upload a CSV into one simple table: one row per record, an integer
    id, and plain text or integer columns.
    """

    kind: str  # Job kind and URL name stem.
    table: str
    noun: str  # "institute"
    label: str  # "Institutes"
    id_headers: tuple[str, ...]  # CSV headers that may hold the id.
    columns: dict[str, str]  # {database column: CSV header}
    required: tuple[str, ...] = ()  # Database columns that can't be blank.
    defaults: dict[str, str] = field(default_factory=dict)  # Used when blank.
    max_length: dict[str, int] = field(default_factory=dict)
    # Database columns that hold a whole number.
    integers: tuple[str, ...] = ()
    # Columns holding the id of another row of this table; each must exist.
    self_references: tuple[str, ...] = ()
    # Columns where blank, NULL and 0 all mean "none"; stored as NULL.
    zero_is_none: tuple[str, ...] = ()
    # The column that names a row, shown after the id in lists of changes.
    name_column: str = ""
    # Columns that are set only when a new row is inserted, never updated.
    insert_only: dict[str, str] = field(default_factory=dict)
    # Turn a CSV value into the stored value, or raise ValueError(reason).
    converters: dict[str, Callable[[str], str]] = field(default_factory=dict)

    @property
    def url(self) -> str:
        return f"/admin/upload/{self.kind}/"


def _fossil_code(value: str) -> str:
    """F is a fossil; E or blank is extant."""
    code = value.strip().upper()
    if code == "F":
        return "1"
    if code in ("E", ""):
        return "2"
    raise ValueError(f"fossil type {value!r} is not F or E")


def _true_false(value: str) -> str:
    code = value.strip().lower()
    if code in ("true", "1"):
        return "1"
    if code in ("false", "0", ""):
        return "0"
    raise ValueError(f"{value!r} is not true or false")


_INSTITUTE_UPLOAD = _SimpleUpload(
    kind="institute",
    table="institute",
    noun="institute",
    label="Institutes",
    id_headers=("id", "uniqueid"),
    columns={
        "abbr": "instabbr",
        "institute_name": "instname",
        "institute_department": "instdept",
        "locality_id": "locality_id",
        "comments": "comments",
    },
    required=("institute_name",),
    name_column="institute_name",
    defaults={"locality_id": "10000"},
    max_length={"abbr": 16, "institute_name": 255, "institute_department": 255},
    integers=("locality_id",),
)

_OBSERVER_UPLOAD = _SimpleUpload(
    kind="observer",
    table="observer",
    noun="observer",
    label="Observers",
    id_headers=("uniqueid", "id"),
    columns={
        "researcher_name": "name",
        "initials": "initials",
        "comments": "comments",
    },
    required=("researcher_name",),
    name_column="researcher_name",
    max_length={"researcher_name": 255, "initials": 4},
)

_TAXON_UPLOAD = _SimpleUpload(
    kind="taxon",
    table="taxon",
    noun="taxon",
    label="Taxa",
    id_headers=("id", "uniqueid"),
    columns={
        "parent_id": "taxon_id",
        "taxonomic_rank_id": "rank_id",
        "label": "taxoname",
        "fossil_id": "E/F|ef",
        "expand_in_tree": "exp",
        "comments": "comments",
    },
    required=("label", "taxonomic_rank_id"),
    name_column="label",
    defaults={"parent_id": "0"},  # 0 means no parent.
    max_length={"label": 255},
    integers=("parent_id", "taxonomic_rank_id"),
    self_references=("parent_id",),
    converters={"fossil_id": _fossil_code, "expand_in_tree": _true_false},
    insert_only={"tree_root": "0"},  # Which taxon is the tree root is not in the CSV.
)

_VARIABLE_UPLOAD = _SimpleUpload(
    kind="variable",
    table="variable",
    noun="variable",
    label="Variables",
    id_headers=("id", "uniqueid"),
    columns={
        "label": "Label",
        "variable_name": "Name",
        "laterality_id": "Laterali_id",
        "datatype_id": "datatype_id",
        "paired_with_id": "paired",
        "comments": "Comments",
    },
    required=("label", "laterality_id"),
    name_column="label",
    max_length={"label": 32, "variable_name": 255},
    integers=("laterality_id", "datatype_id", "paired_with_id"),
    self_references=("paired_with_id",),
    zero_is_none=("paired_with_id",),
)

_SIMPLE_UPLOADS = {
    u.kind: u
    for u in (_INSTITUTE_UPLOAD, _OBSERVER_UPLOAD, _TAXON_UPLOAD, _VARIABLE_UPLOAD)
}


def _cell(raw: dict, header: str) -> str:
    """The stripped value under the header, or under any "A|B" alternative."""
    for name in header.split("|"):
        value = (raw.get(name) or "").strip()
        if value:
            return value
    return ""


def _head(spec: _SimpleUpload, col: str) -> str:
    """The column's main CSV header, for messages."""
    return spec.columns[col].split("|")[0]


def _simple_id(spec: _SimpleUpload, raw: dict) -> str:
    for header in spec.id_headers:
        value = (raw.get(header) or "").strip()
        if value:
            return value
    return ""


def _read_simple_csv(spec: _SimpleUpload, csv_path: str) -> list[dict]:
    """Return the CSV's rows that have an id, keyed by database column."""
    rows = []
    with open_csv(csv_path) as f:
        for raw in csv_mod.DictReader(f):
            row_id = _simple_id(spec, raw)
            if _is_empty_row(raw) or not row_id:
                continue
            row = {"id": row_id}
            for col, header in spec.columns.items():
                value = _cell(raw, header)
                if col in spec.zero_is_none and value == "0":
                    value = ""
                value = value or spec.defaults.get(col, "")
                if col in spec.converters:
                    try:
                        value = spec.converters[col](value)
                    except ValueError:
                        pass  # Reported by _validate_simple_csv.
                row[col] = value
            rows.append(row)
    return rows


def _validate_simple_csv(spec: _SimpleUpload, csv_path: str) -> list[str]:
    errors: list[str] = []
    seen_ids: set[str] = set()
    dup_ids: set[str] = set()

    with open_csv(csv_path) as f:
        for i, raw in enumerate(csv_mod.DictReader(f), start=2):
            if _is_empty_row(raw):
                continue
            row_id = _simple_id(spec, raw)
            if not row_id:
                errors.append(f"Row {i}: missing id")
                continue
            if not row_id.isdigit():
                errors.append(f"Row {i}: id {row_id!r} is not a whole number")
                continue
            for col in spec.required:
                if not _cell(raw, spec.columns[col]):
                    errors.append(
                        f"Row {i} (id={row_id}): missing {spec.noun} "
                        f"{_head(spec, col)}"
                    )
            for col, limit in spec.max_length.items():
                value = _cell(raw, spec.columns[col])
                if len(value) > limit:
                    errors.append(
                        f"Row {i} (id={row_id}): {_head(spec, col)} is "
                        f"{len(value)} characters; the limit is {limit}"
                    )
            for col in spec.integers:
                value = _cell(raw, spec.columns[col])
                if value and not value.isdigit():
                    errors.append(
                        f"Row {i} (id={row_id}): {_head(spec, col)} {value!r} "
                        "is not a whole number"
                    )
            for col, convert in spec.converters.items():
                try:
                    convert(_cell(raw, spec.columns[col]))
                except ValueError as e:
                    errors.append(f"Row {i} (id={row_id}): {e}")
            if row_id in seen_ids and row_id not in dup_ids:
                errors.append(f"Repeated {spec.noun} id: {row_id}")
                dup_ids.add(row_id)
            seen_ids.add(row_id)

    errors.extend(_check_self_references(spec, csv_path, seen_ids))
    return errors


def _check_self_references(
    spec: _SimpleUpload, csv_path: str, file_ids: set[str]
) -> list[str]:
    """Each parent/partner id must belong to a row in the file or the database."""
    if not spec.self_references:
        return []
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT id FROM {spec.table}")
        known = file_ids | {str(r[0]) for r in cursor.fetchall()}
    errors: list[str] = []
    for row in _read_simple_csv(spec, csv_path):
        for col in spec.self_references:
            value = row[col]
            if value and value != "0" and value not in known:
                errors.append(
                    f"{spec.noun.capitalize()} {row['id']}: {_head(spec, col)} "
                    f"{value} is not the id of any {spec.noun}"
                )
    return errors


def _preview_simple_counts(
    spec: _SimpleUpload, csv_path: str, details: list[str] | None = None
) -> dict[str, int]:
    with connection.cursor() as cursor:
        inserts, updates = _preview_counts_via_db(
            cursor,
            spec.table,
            list(spec.columns),
            _read_simple_csv(spec, csv_path),
            zero_is_none=spec.zero_is_none,
            name_col=spec.name_column,
            details=details,
        )
    return {"insert": inserts, "update": updates}


@_all_or_nothing
def _upsert_simple_data(
    spec: _SimpleUpload, csv_path: str
) -> tuple[list[str], dict[str, int]]:
    errors: list[str] = []
    counts = {"inserted": 0, "updated": 0}
    rows = _read_simple_csv(spec, csv_path)
    cols = list(spec.columns)
    # Leave a value alone if it differs only by NULL vs. '' or outer spaces,
    # so that the preview and the upload agree on what changes.
    assignments = ", ".join(
        (
            f"{c} = IF(COALESCE(CAST(NULLIF({c}, 0) AS CHAR), '') = "
            f"COALESCE(CAST(VALUES({c}) AS CHAR), ''), {c}, VALUES({c}))"
            if c in spec.zero_is_none
            else f"{c} = IF(BINARY TRIM(COALESCE({c}, '')) = "
            f"BINARY COALESCE(VALUES({c}), ''), {c}, VALUES({c}))"
        )
        for c in cols
    )
    insert_cols = cols + list(spec.insert_only)
    sql = (
        f"INSERT INTO {spec.table} (id, {', '.join(insert_cols)}) "
        f"VALUES ({', '.join(['%s'] * (len(insert_cols) + 1))}) "
        f"ON DUPLICATE KEY UPDATE {assignments}"
    )

    with connection.cursor() as cursor:
        existing_ids: set[str] = set()
        ids = [r["id"] for r in rows]
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            fmt = ",".join(["%s"] * len(chunk))
            cursor.execute(f"SELECT id FROM {spec.table} WHERE id IN ({fmt})", chunk)
            existing_ids.update(str(r[0]) for r in cursor.fetchall())

        for row in rows:
            try:
                with transaction.atomic():
                    cursor.execute(
                        sql,
                        [row["id"]]
                        + [row[c] or None for c in cols]
                        + list(spec.insert_only.values()),
                    )
                    rc = cursor.rowcount
                if row["id"] not in existing_ids:
                    counts["inserted"] += 1
                elif rc == 2:
                    counts["updated"] += 1
            except Exception as e:
                errors.append(
                    f"Failed to insert {spec.noun} {row['id']}: "
                    f"{_format_db_error(e, row)}"
                )

    return errors, counts


def _upload_simple_csv(request: HttpRequest, spec: _SimpleUpload) -> HttpResponse:
    message = None
    message_class = "success"
    if request.method == "POST":
        csv_file = request.FILES.get("csv_file")
        if not csv_file:
            message = "No file selected."
            message_class = "errornote"
        elif not csv_file.name or not csv_file.name.endswith(".csv"):
            message = "File must be a CSV."
            message_class = "errornote"
        else:
            filename: str = csv_file.name
            tmp_path = path.join(settings.DOWNLOAD_ROOT, filename)
            job = {
                "filename": filename,
                "kind": spec.kind,
                "label": spec.label,
                "noun": spec.noun,
                "upload_url": spec.url,
            }
            try:
                with open(tmp_path, "wb") as f:
                    for chunk in csv_file.chunks():
                        f.write(chunk)
                validation_errors = _validate_simple_csv(spec, tmp_path)
                job_id = str(uuid.uuid4())
                if validation_errors:
                    try:
                        remove(tmp_path)
                    except OSError:
                        pass
                    _write_job(
                        job_id,
                        {
                            **job,
                            "done": True,
                            "success": False,
                            "errors": validation_errors,
                        },
                    )
                else:
                    changed_rows: list[str] = []
                    preview = _preview_simple_counts(spec, tmp_path, changed_rows)
                    _write_job(
                        job_id,
                        {
                            **job,
                            "done": True,
                            "success": True,
                            "errors": [],
                            "preview": preview,
                            "changed_rows": changed_rows,
                            "simple_path": tmp_path,
                        },
                    )
                return redirect(f"/admin/upload/status/{job_id}/")
            except Exception as e:
                message = f"Upload failed: {e}"
                message_class = "errornote"
    return render(
        request,
        "admin/upload_simple.html",
        {
            "message": message,
            "message_class": message_class,
            "title": f"Upload {spec.noun.capitalize()} CSV",
            "spec": spec,
            "expected": ", ".join(
                [spec.id_headers[0]] + [h.split("|")[0] for h in spec.columns.values()]
            ),
        },
    )


@staff_member_required
def upload_institute_csv(request: HttpRequest) -> HttpResponse:
    return _upload_simple_csv(request, _INSTITUTE_UPLOAD)


@staff_member_required
def upload_observer_csv(request: HttpRequest) -> HttpResponse:
    return _upload_simple_csv(request, _OBSERVER_UPLOAD)


@staff_member_required
def upload_taxon_csv(request: HttpRequest) -> HttpResponse:
    return _upload_simple_csv(request, _TAXON_UPLOAD)


@staff_member_required
def upload_variable_csv(request: HttpRequest) -> HttpResponse:
    return _upload_simple_csv(request, _VARIABLE_UPLOAD)


def _scalar_upload(request: HttpRequest, data: _ScalarData) -> HttpResponse:
    message = None
    message_class = "success"
    if request.method == "POST":
        table = request.POST.get("table", "")
        csv_file = request.FILES.get("csv_file")
        if table not in UPLOAD_TABLES:
            message = f"Invalid table: {table}"
            message_class = "errornote"
        elif not csv_file:
            message = "No file selected."
            message_class = "errornote"
        elif not csv_file.name or not csv_file.name.endswith(".csv"):
            message = "File must be a CSV."
            message_class = "errornote"
        else:
            filename: str = csv_file.name
            tmp_path = path.join(settings.DOWNLOAD_ROOT, filename)
            try:
                with open(tmp_path, "wb") as f:
                    for chunk in csv_file.chunks():
                        f.write(chunk)
                job_id = str(uuid.uuid4())
                _write_job(job_id, {"done": False, "filename": filename})
                threading.Thread(
                    target=_run_script,
                    args=(job_id, table, tmp_path, filename, data),
                    daemon=True,
                ).start()
                from django.shortcuts import redirect as _redirect

                return _redirect(f"/admin/upload/status/{job_id}/")
            except Exception as e:
                message = f"Upload failed: {e}"
                message_class = "errornote"
    return render(
        request,
        "admin/upload.html",
        {
            "message": message,
            "message_class": message_class,
            "title": data.title,
            "data_noun": data.noun,
            "other_noun": "tooth" if data is _SKULL else "skull",
        },
    )


@staff_member_required
def upload_csv(request: HttpRequest) -> HttpResponse:
    return _scalar_upload(request, _TOOTH)


@staff_member_required
def upload_skull_csv(request: HttpRequest) -> HttpResponse:
    return _scalar_upload(request, _SKULL)


@staff_member_required
def upload_status(request: HttpRequest, job_id: str) -> HttpResponse:
    job = _read_job(job_id)
    if job is None:
        return HttpResponse("Job not found.", status=404)

    if request.method == "POST":
        action = request.POST.get("action")
        if action in ("cancel", "done"):
            for key in (
                "sess_path",
                "scalar_path",
                "specimen_path",
                "locality_path",
                "country_path",
                "simple_path",
            ):
                p = job.get(key)
                if p:
                    try:
                        remove(p)
                    except OSError:
                        pass
            try:
                remove(_job_path(job_id))
            except OSError:
                pass
            kind = job.get("kind", "teeth")
            has_pending = any(
                job.get(k)
                for k in (
                    "sess_path",
                    "scalar_path",
                    "specimen_path",
                    "locality_path",
                    "country_path",
                    "simple_path",
                )
            )
            if action == "done":
                url = "/admin/#upload-data"
            elif has_pending:
                if kind == "specimen":
                    url = "/admin/upload/specimen/"
                elif kind == "locality":
                    url = "/admin/upload/locality/"
                elif kind == "country":
                    url = "/admin/upload/country/"
                elif kind in _SCALAR_DATA:
                    url = _SCALAR_DATA[kind].url
                elif kind in _SIMPLE_UPLOADS:
                    url = _SIMPLE_UPLOADS[kind].url
                else:
                    url = "/admin/upload/"
            else:
                url = "/admin/"
            return redirect(url)
        if action == "confirm":
            kind = job.get("kind", "teeth")
            if kind == "specimen":
                specimen_path = job.get("specimen_path", "")
                upsert_errors, counts = _upsert_specimen_data(specimen_path)
                try:
                    remove(specimen_path)
                except OSError:
                    pass
            elif kind == "locality":
                locality_path = job.get("locality_path", "")
                upsert_errors, counts = _upsert_locality_data(locality_path)
                try:
                    remove(locality_path)
                except OSError:
                    pass
            elif kind == "country":
                country_path = job.get("country_path", "")
                upsert_errors, counts = _upsert_country_data(country_path)
                try:
                    remove(country_path)
                except OSError:
                    pass
            elif kind in _SIMPLE_UPLOADS:
                simple_path = job.get("simple_path", "")
                upsert_errors, counts = _upsert_simple_data(
                    _SIMPLE_UPLOADS[kind], simple_path
                )
                try:
                    remove(simple_path)
                except OSError:
                    pass
            else:
                sess_path = job.get("sess_path", "")
                scalar_path = job.get("scalar_path", "")
                skipped = set(job.get("skipped_session_ids", []))
                upsert_errors, counts = _replace_scalar_data(
                    sess_path,
                    scalar_path,
                    skipped,
                    _SCALAR_DATA.get(kind, _TOOTH),
                )
                for p in (sess_path, scalar_path):
                    try:
                        remove(p)
                    except OSError:
                        pass
            confirmed_job = {
                "done": True,
                "success": not upsert_errors,
                "errors": upsert_errors,
                "counts": counts,
                "filename": job.get("filename", ""),
                "kind": kind,
                "label": job.get("label", ""),
                "noun": job.get("noun", ""),
                "data_noun": job.get("data_noun", ""),
                "upload_url": job.get("upload_url", ""),
                "changed_rows": job.get("changed_rows", []),
                "comparison": job.get("comparison"),
                "confirmed": True,
            }
            _write_job(job_id, confirmed_job)
            return redirect(f"/admin/upload/status/{job_id}/")

    if request.headers.get("Accept") == "application/json":
        return HttpResponse(json.dumps(job), content_type="application/json")

    if job.get("done") and (job.get("confirmed") or job.get("errors")):
        try:
            remove(_job_path(job_id))
        except OSError:
            pass

    backup_name = request.GET.get("backup_msg", "")
    backup_msg = ""
    if backup_name:
        m = re.match(r"^.+_(\d{8})_(\d{4})$", backup_name)
        if m:
            try:
                dt = datetime.strptime(f"{m.group(1)}_{m.group(2)}", "%Y%m%d_%H%M")
                backup_msg = dt.strftime("%-d %B %Y, %H:%M").replace(
                    dt.strftime("%-d"), _ordinal(dt.day), 1
                )
            except ValueError:
                backup_msg = backup_name

    last_backup_label = ""
    if job.get("done") and not job.get("errors") and not job.get("confirmed"):
        kind = job.get("kind", "teeth")
        if kind == "specimen":
            tables = ["specimen"]
        elif kind == "locality":
            tables = ["locality"]
        elif kind == "country":
            tables = ["country"]
        elif kind in _SIMPLE_UPLOADS:
            tables = [_SIMPLE_UPLOADS[kind].table]
        else:
            tables = ["session", "data_scalar"]
        backups = _get_backups()
        candidates = [backups[t][0][1] for t in tables if backups.get(t)]
        if candidates:
            last_backup_label = candidates[0]

    return render(
        request,
        "admin/upload_status.html",
        {
            "job": job,
            "job_id": job_id,
            "title": "Upload Status",
            "backup_msg": backup_msg,
            "last_backup_label": last_backup_label,
        },
    )


@staff_member_required
def upload_specimen_csv(request: HttpRequest) -> HttpResponse:
    message = None
    message_class = "success"
    if request.method == "POST":
        csv_file = request.FILES.get("csv_file")
        if not csv_file:
            message = "No file selected."
            message_class = "errornote"
        elif not csv_file.name or not csv_file.name.endswith(".csv"):
            message = "File must be a CSV."
            message_class = "errornote"
        else:
            filename: str = csv_file.name
            tmp_path = path.join(settings.DOWNLOAD_ROOT, filename)
            try:
                with open(tmp_path, "wb") as f:
                    for chunk in csv_file.chunks():
                        f.write(chunk)
                job_id = str(uuid.uuid4())
                _write_job(job_id, {"done": False, "filename": filename})
                threading.Thread(
                    target=_run_specimen_script,
                    args=(job_id, tmp_path, filename),
                    daemon=True,
                ).start()
                return redirect(f"/admin/upload/status/{job_id}/")
            except Exception as e:
                message = f"Upload failed: {e}"
                message_class = "errornote"
    return render(
        request,
        "admin/upload_specimen.html",
        {
            "message": message,
            "message_class": message_class,
            "title": "Upload Specimen CSV",
        },
    )


@staff_member_required
def backup_table(request: HttpRequest) -> HttpResponse:
    message = None
    message_class = "success"
    if request.method == "POST":
        table = request.POST.get("table", "")
        next_url = request.POST.get("next", "")
        if table not in BACKUP_TABLES:
            message = f"Invalid table: {table}"
            message_class = "errornote"
        else:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M")
            backup_name = f"{table}_{timestamp}"
            next_url = request.POST.get("next", "")
            try:
                with connection.cursor() as cursor:
                    # LIKE copies indexes (not foreign keys); AS SELECT copies neither.
                    cursor.execute(f"CREATE TABLE `{backup_name}` LIKE `{table}`")
                    cursor.execute(
                        f"INSERT INTO `{backup_name}` SELECT * FROM `{table}`"
                    )
                if next_url and next_url.startswith("/"):
                    sep = "&" if "?" in next_url else "?"
                    return redirect(f"{next_url}{sep}backup_msg={backup_name}")
                message = f"Backup created: {backup_name}"
            except Exception as e:
                message = f"Backup failed: {e}"
                message_class = "errornote"
    return render(
        request,
        "admin/backup.html",
        {"message": message, "message_class": message_class, "title": "Back Up Table"},
    )


def email(request: HttpRequest) -> HttpResponse:
    """Render access request form; submission opens user's email client via mailto."""
    request.session["page_title"] = "Email Administrator"
    form = EmailForm()
    return render(request, "web/email.jinja", {"form": form})


def entity_relation_diagram(request: HttpRequest) -> HttpResponse:
    """Retrieve relational database table pdf."""
    request.session["page_title"] = "Database Structure"
    return render(request, "web/entity_relation_diagram.jinja", {})


def export(
    request: HttpRequest, scalar_or_3d: str, which_3d_output_type: str = ""
) -> HttpResponse:
    if not user_has_group_access(request.user):
        return HttpResponseForbidden(
            "Full downloads are only available to logged-in members. "
            "Preview-only accounts are limited to the five-specimen preview."
        )

    directory_name, file_to_download = set_up_download(request)
    if scalar_or_3d.lower() == "scalar":
        output_file_name = path.join(
            settings.DOWNLOAD_ROOT, directory_name, file_to_download
        )
        stream_scalar_export(request, output_file_name)
    else:
        _, query_results = execute_query(request, scalar_or_3d)
        collate_metadata(request, query_results, directory_name, file_to_download)
    request.session["page_title"] = f"PRIMO Download {scalar_or_3d} Data"
    return download(scalar_or_3d, directory_name, file_to_download)


def create_3d_output_string(
    request: HttpRequest, query_results: List[Dict[Any, Any]], output_file_type: str
) -> None:
    """
    Collate data returned from 3D SQL query.
    Print out two files: a csv of metadata and a GRFND file. Fields
    included in metadata are enumerated below.

    NOTE: unlike the scalar export path (see stream_scalar_export), this
    builds the entire output_str in memory before writing it out, and its
    caller (query_3d, currently disabled/commented out above) fetches the
    full 3D result set via a single unbounded cursor.fetchall(). 3D isn't
    exposed via any URL right now, so this hasn't caused problems, but if
    3D querying/export is reintroduced, it will need the same large-result
    treatment as the scalar path (SQL-level limiting for previews, streaming
    the query/write for downloads) or it can reintroduce the original
    "large query overloads the request" problem this issue was about.
    """

    newline_char = request.session["newline_char"]
    # missing_pts will be output in metadata csv file. key is specimen id,
    # value is string of missing points for specimen.

    missing_pts = {}

    # Header is different, otherwise files are nearly identical.
    num_query_results = len(query_results)
    num_sessions = len(request.session["sessions"])
    if output_file_type == "morpho":
        # Morphologika file format:
        # [individuals]
        # number of individuals
        # [landmarks]
        # number of landmarks (total specimens/total number of sampled points)
        #    where each sampled point has x, y, and z components
        # [dimensions]
        # 3
        # [names]
        # specimen ids
        # [rawpoints]
        # datapoints as x \t y \t z (TODO: are these ordered?)
        output_str = (newline_char * 2).join(
            [
                "[individuals]",
                str(num_query_results),
                "[landmarks]",
                str(num_query_results / num_sessions),
                "[dimensions]",
                "3",
                "[names]",
            ]
        )
    else:  # GRFND file
        # GRFND file format:
        # 1 number of individuals L 3*number of landmarks 1 9999 DIM-3
        # datapoints as x \t y \t z (TODO: are these ordered?)
        output_str = (
            f"1 {num_query_results}L "
            f"{3 * num_query_results / num_sessions} 1 9999 "
            f"DIM=3{newline_char}"
        )

    for row in query_results:
        output_str += f"{row['specimen_id']}{newline_char}"
    # data points
    if output_file_type == "morpho":
        output_str += f"{newline_char}[rawpoints]{newline_char}"
    # point_ctr will be used to track which points are missing for a given
    # sessiom/specimen.
    missing_point_ctr = 1
    current_specimen = -1  # Keeps track of when new specimen data starts.
    for row in query_results:
        if row["specimen_id"] != current_specimen:
            current_specimen = row["specimen_id"]
            if output_file_type == "morpho":
                output_str += (
                    newline_char
                    + "'"
                    + row["hypocode"].replace("/ /", "_")
                    + newline_char
                )
            else:
                output_str += newline_char
            missing_pts[row["specimen_id"]] = ""
            missing_point_ctr = 1
        if (
            str(row["x"]) == "9999.0"
            and str(row["y"]) == "9999.0"
            and str(row["z"]) == "9999.0"
        ):
            output_str += "9999\t9999\t9999" + newline_char
            missing_pts[row["specimen_id"]] += " " + str(missing_point_ctr)

        else:
            output_str += f"{row['x']}\t{row['y']}\t{row['z']}{newline_char}"

        missing_point_ctr += 1
    request.session["missing_pts"] = missing_pts

    with open(
        path.join(
            settings.DOWNLOAD_ROOT, request.session["directory_name"], "3d_data.txt"
        ),
        "w",
    ) as outfile:
        outfile.write(output_str)


def get_3D_data(request: HttpRequest) -> List[Dict[Any, Any]]:
    """Execute query for actual 3D points, i.e. not metadata."""

    base = (
        "SELECT DISTINCT session.id AS session_id, "
        "                specimen.id AS specimen_id, "
        "                specimen.hypocode AS hypocode, "
        "                data_3d.x, "
        "                data_3d.y, "
        "                data_3d.z, "
        "                data_3d.datindex, "
        "                data_3d.variable_id, "
        "                observer.researcher_name AS researcher_name "
        "FROM data_3d "
        "     JOIN variable ON data_3d.variable_id = variable.id"
        "     JOIN session ON data_3d.session_id = session.id"
        "     JOIN specimen ON session.specimen_id = specimen.id"
        "     JOIN observer ON session.observer_id = observer.id"
    )

    where = " WHERE session_id IN %s"
    # group_by = " GROUP BY session_id"
    ordering = " ORDER BY specimen_id, variable_id, data_3d.datindex ASC"
    final_sql = f"{base} {where} {ordering};"

    with connection.cursor() as cursor:
        cursor.execute(final_sql, [request.session["sessions"]])
        # Now return all rows as a dictionary object. Note that each variable
        # name will have its own row, so I'm going to have to jump through some
        # hoops to get the names out correctly for the table headers in the view.

        columns = [col[0] for col in cursor.description]
        query_results = [dict(zip(columns, row)) for row in cursor.fetchall()]
    # Not a session variable because it's a dictionary.
    return query_results


def get_specimen_metadata(scalar_or_3d: str) -> list[Tuple[str, str]]:
    """
    Return a list of tuples with SQL column name:csv column name as key:value.
    Created a fn because this was called all over the place.
    """

    if scalar_or_3d.lower() == "3d":
        three_d_list = [
            ("protocol", "Protocol"),
            ("missing_pts", "Missing points (indexed by specimen starting at 1)"),
            ("session_id", "Session ID"),
        ]
    else:
        three_d_list = []
    return [
        ("specimen_id", "Specimen ID"),
        ("hypocode", "Hypocode"),
        ("collection_acronym", "Collection Acronym"),
        ("catalog_number", "Catalog No."),
        ("taxon_label", "Taxon name"),
        ("sex_type", "Sex"),
        ("taxonomic_type", "Type Status"),
        ("mass", "Mass"),
        ("fossil_or_extant", "Fossil or Extant"),
        ("captive_or_wild", "Captive or Wild"),
        ("original_or_cast", "Original or Cast"),
        ("session_comments", "Session Comments"),
        ("specimen_comments", "Specimen Comments"),
        #  ("age_class", "Age Class"),
        ("locality_name", "Locality"),
        ("country_name", "Country"),
        ("researcher_name", "Observer"),
    ] + three_d_list


def init_query_table(scalar_or_3d: str, query_result: Dict[str, str]) -> Dict[str, str]:
    """
    Initialize query table (actually a dictionary) that is to be used for data
    that will be pushed out to view. A single query row is received and put into
    dictionary.
    """
    output = {
        key[0]: query_result[key[0]] for key in get_specimen_metadata(scalar_or_3d)
    }
    output["variable_label"] = query_result["variable_label"]
    output["scalar_value"] = query_result["scalar_value"]
    return output


def log_in(request: HttpRequest) -> HttpResponse:
    request.session["page_title"] = "Login"
    form = LoginForm(request.POST or None)

    if "next" in request.GET:
        next_page = request.GET["next"]
    else:
        next_page = "/"
    if request.method == "POST" and form.is_valid():
        username = request.POST.get("user_name")
        password = request.POST.get("password")
        next_page = request.POST.get("next") or next_page
        user = authenticate(username=username, password=password)

        if user is not None and user.is_active:
            login(request, user)
            profile = getattr(user, "profile", None)
            if profile and profile.must_change_password:
                return redirect("change_password")
            return redirect(next_page)
        return render(
            request,
            "web/login.jinja",
            {
                "form": form,
                "error": (
                    "Your username/password combination"
                    " didn’t match. Please try again."
                ),
                "next": next_page,
            },
        )
    return render(
        request,
        "web/login.jinja",
        {
            "form": form,
            "next": next_page,
            "error": None,
        },
    )


@login_required
def change_password(request: HttpRequest) -> HttpResponse:
    error = None
    if request.method == "POST":
        new_password = request.POST.get("new_password", "")
        confirm_password = request.POST.get("confirm_password", "")
        if not new_password:
            error = "Password cannot be empty."
        elif new_password != confirm_password:
            error = "Passwords do not match."
        else:
            request.user.set_password(new_password)
            request.user.save()
            profile = getattr(request.user, "profile", None)
            if profile:
                profile.must_change_password = False
                profile.save()
            login(request, request.user)  # type: ignore[arg-type]
            return redirect("/")
    return render(request, "web/change_password.jinja", {"error": error})


@login_required
def logout_view(request: HttpRequest) -> HttpResponse:
    request.session["page_title"] = "Logout"
    logout(request)
    return render(request, "web/logout.jinja")


@login_required
def parameter_selection(request: HttpRequest, current_table: str = "") -> HttpResponse:
    """Select all parameters for current_table."""
    tree_data: list[dict] = []
    tree_selection: dict[str, bool] = {}
    request.session["page_title"] = f"{current_table.capitalize()} Selection"
    if current_table == "variable":
        if request.session["table_selections"]["bodypart"]:
            with connection.cursor() as variable_query:
                sql = (
                    "SELECT v.variable_name AS var_name, "
                    "       v.label AS var_label, "
                    "       v.id AS var_id, "
                    "       bps.id AS bodypart_id, "
                    "       bps.label AS bodypart_name "
                    "FROM variable v"
                    "    JOIN bodypart_variable bv"
                    "         ON v.id = bv.variable_id "
                    "    JOIN (SELECT bodypart.id, bodypart.label "
                    "            FROM bodypart "
                    "           WHERE id IN %s) AS bps "
                    "      ON bps.id = bv.bodypart_id "
                    "ORDER BY v.id"
                )

                variable_query.execute(
                    sql, [request.session["table_selections"]["bodypart"]]
                )
                columns = [col[0] for col in variable_query.description]
                vals = [dict(zip(columns, row)) for row in variable_query.fetchall()]
                if not vals:
                    messages.warning(
                        request,
                        (
                            "No variables are associated with the selected bodyparts. "
                            "Please reselect bodyparts."
                        ),
                    )

        else:
            vals = (
                apps.get_model(
                    app_label="web",
                    model_name=current_table.capitalize(),
                )
                .objects.values(
                    "variable_name",
                    "label",
                    "bodypartvariable__bodypart_id",
                )
                .all()
            )

    elif current_table in ("bodypart", "taxon"):
        vals = []
        tree_data, tree_selection = build_tree_json(
            current_table,
            request.session["table_selections"][current_table],
        )

    elif current_table in ("fossil", "sex"):
        current_model = apps.get_model(
            app_label="web",
            model_name=current_table.capitalize(),
        )
        vals = current_model.objects.values("id", "label").all()
    else:
        raise ValueError(f"Unexpected current_table value: {current_table!r}")

    selected_ids = set(request.session["table_selections"].get(current_table, []))

    return render(
        request,
        "web/parameter_selection.jinja",
        {
            "current_table": current_table,
            "values": vals,
            "selected_ids": selected_ids,
            "tree_data_json": json.dumps(tree_data),
            "tree_selection_json": json.dumps(tree_selection),
        },
    )


@login_required
def initialize_query(
    request: HttpRequest, scalar_or_3d: str = "Scalar"
) -> HttpResponse:
    """
    For scalar queries send parameter_selection to front end. Once all
    parameters are set, give option to call results, e.g. query_scalar().

    Tables will be all of the tables that are available to search on for a
    particular search type (e.g. scalar or 3D). Of those tables, sex and
    fossil will be pre-filled with all values selected. In that case,
    do a second query for all possible values and fill those values in.
    """
    request.session["page_title"] = f"{scalar_or_3d} Query Wizard"
    if request.method == "POST":
        # If there's a POST, then parameter_selection has been called and some
        # values have been sent back. But there's a possibility that we've changed
        # query types in the meantime, so check for that as well.
        current_table = request.POST.get("table")

        if request.POST.get("commit") == "Submit checked options":
            selected_rows: list[int] = [
                int(item) for item in request.POST.getlist("id")
            ]
            if request.POST.get("table") == "bodypart":
                request.session["table_selections"]["variable"] = []
            request.session["table_selections"][current_table] = selected_rows
    if not request.session["tables"] or request.session["scalar_or_3d"] != scalar_or_3d:
        # If tables isn't set, query for all tables and set up both tables and
        # selected lists. Note that "tables" will exist as key either way.
        # Note for this query that "tables" is set as the related name in Models.py.
        request.session["scalar_or_3d"] = scalar_or_3d
        tables = QueryWizardQuery.objects.get(
            data_table=scalar_or_3d.capitalize()
        ).tables.all()
        # selected will hold all preselected data (e.g. sex: [1, 2, 3, 4, 5, 9]).
        selected = {}
        request.session["tables"] = []
        request.session["table_selections"] = {}

        for table in tables:
            # if len(request.session['selected'][table.table_name]) == 0:
            request.session["tables"].append(
                {
                    "table_name": table.filter_table_name,
                    "display_name": table.display_name,
                }
            )

            if table.preselected:
                filter_table_name = table.filter_table_name
                if filter_table_name is None:
                    raise ValueError(f"Table {table} is missing filter_table_name")
                model = apps.get_model(
                    app_label="web",
                    model_name=filter_table_name.capitalize(),
                )
                values = model.objects.values("id").all()
                # Because vals is a list of dicts in format 'id': value.
                request.session["table_selections"][filter_table_name] = [
                    value["id"] for value in values
                ]
            else:
                request.session["table_selections"][table.filter_table_name] = []
                # So I can use 'if selected[table]' in initialize_query.jinja.

    selected = request.session["table_selections"]
    # I coudn't figure out any way to do this other than to check each time.
    finished = True

    for table in request.session["tables"]:
        if not selected[table["table_name"]]:
            finished = False

    request.session.modified = True
    return render(
        request,
        "web/initialize_query.jinja",
        {
            "scalar_or_3d": scalar_or_3d,
            "tables": request.session["tables"],
            "selected": selected,
            "finished": finished,
        },
    )


def _get_public_group_id() -> int | None:
    """Return the id of the 'non-member' group, or None if it doesn't exist."""
    try:
        return Group.objects.get(name="non-member").id
    except Group.DoesNotExist:
        return None


def get_accessible_group_ids(user: AbstractBaseUser | AnonymousUser) -> List[int]:
    """
    Return the list of session.group_id values `user` may query.

    Admin users (superuser, staff, or members of the 'admin' group) see all
    session groups. Every other visitor can see the 'non-member' group; authenticated
    users additionally see data in any other Django auth Group they belong to.
    If the 'non-member' group is missing, unauthenticated users get no results
    and authenticated users see only their own groups.
    """
    if user.is_authenticated:
        concrete = cast(User, user)
        if (
            concrete.is_superuser
            or concrete.is_staff
            or concrete.groups.filter(name="admin").exists()
        ):
            return list(Group.objects.values_list("id", flat=True))
    public_id = _get_public_group_id()
    group_ids: set[int] = {public_id} if public_id is not None else set()
    if user.is_authenticated:
        concrete = cast(User, user)
        group_ids.update(concrete.groups.values_list("id", flat=True))
    return list(group_ids)


def user_has_group_access(user: AbstractBaseUser | AnonymousUser) -> bool:
    """
    Return True if `user` should get full (non-preview) query results.

    This is true for authenticated users who belong to at least one group
    besides the 'non-member' public group. Unauthenticated visitors and users
    with no group membership beyond that only ever get a truncated preview.
    """
    if not user.is_authenticated:
        return False
    public_id = _get_public_group_id()
    qs = cast(User, user).groups
    return qs.exclude(id=public_id).exists() if public_id is not None else qs.exists()


def execute_query(
    request: HttpRequest, scalar_or_3d: str, limit_to_five: bool = False
) -> Tuple[str, List[Dict[Any, Any]]]:
    """Set up the query SQL. Do query. Call result table display."""
    if scalar_or_3d.lower() == "scalar":
        with connection.cursor() as variable_query:
            variable_query.execute(
                "SELECT label "
                "  FROM variable "
                " WHERE variable.id "
                "    IN %s "
                "ORDER BY label ASC;",
                [request.session["table_selections"]["variable"]],
            )
            request.session["variable_labels"] = [
                label[0] for label in variable_query.fetchall()
            ]

    group_ids = get_accessible_group_ids(request.user)

    sql_query = set_up_sql_query(True, limit_to_five)

    params = [
        group_ids,
        request.session["table_selections"]["sex"],
        request.session["table_selections"]["fossil"],
        request.session["table_selections"]["taxon"],
        request.session["table_selections"]["variable"],
    ]
    if limit_to_five:
        # The limiting subquery embeds a second copy of the WHERE clause
        # (see set_up_sql_query), so its params need to appear again too.
        params = params * 2

    with connection.cursor() as cursor:
        cursor.execute(sql_query, params)
        columns = [col[0] for col in cursor.description]
        return sql_query, [dict(zip(columns, row)) for row in cursor.fetchall()]


def preview(request: HttpRequest) -> HttpResponse:
    """Set up the scalar query SQL. Do query. Call result table display."""
    request.session["page_title"] = f"{request.session['scalar_or_3d']} Results Preview"

    sql_query, query_results = execute_query(
        request, request.session["scalar_or_3d"], limit_to_five=True
    )

    are_results = True
    tabulated_query_results = tabulate_scalar(
        query_results,
        True,
    )

    are_results = bool(tabulated_query_results)

    group_ids = get_accessible_group_ids(request.user)
    count_params = [
        group_ids,
        request.session["table_selections"]["sex"],
        request.session["table_selections"]["fossil"],
        request.session["table_selections"]["taxon"],
        request.session["table_selections"]["variable"],
    ]
    count_sql = set_up_sql_query(True, count_only=True)
    with connection.cursor() as cursor:
        cursor.execute(count_sql, count_params)
        total_specimens: int = cursor.fetchone()[0]

    # This is for use in export_csv_file().
    submission_values = [
        group_ids,
        request.session["table_selections"]["sex"],
        request.session["table_selections"]["fossil"],
        request.session["table_selections"]["taxon"],
    ]
    if request.session["scalar_or_3d"].lower() == "scalar":
        submission_values.append(request.session["table_selections"]["variable"])
    # sql_query embeds the WHERE clause (and its %s placeholders) twice when
    # limit_to_five is used (see set_up_sql_query), so double these too.
    submission_values = submission_values * 2
    context = {
        "final_sql": sql_query.replace("%s", "{}").format(*submission_values),
        "are_results": are_results,
        "total_specimens": total_specimens,
        "preview_only": not user_has_group_access(request.user),
        "specimen_metadata": get_specimen_metadata(request.session["scalar_or_3d"]),
        "user": request.user.username,
        "query_results": tabulated_query_results,
    }
    if request.session["scalar_or_3d"].lower() == "scalar":
        context["variable_labels"] = request.session["variable_labels"]
        context["variable_ids"] = request.session["table_selections"]["variable"]
        context["query_results"] = tabulated_query_results
    else:
        # This is a list of all the session that will be returned from the query
        # so I can send it to `get_3D_data()` for a second query to get the actual data.
        # I'm using a set because each point is its own line in the output. A list
        # would have repeated data.
        sessions = set()
        for item in query_results:
            sessions.add(item["session_id"])
    return render(request, "web/preview.jinja", context)


@login_required
def query_start(request: HttpRequest) -> HttpResponse:
    """Start or reset query by creating or emptying data structures."""
    request.session["page_title"] = "Query Wizard"
    request.session["tables"] = []
    request.session["selected"] = {}
    request.session["selected"]["table"] = []
    request.session["scalar_or_3d"] = ""
    request.session["variable_labels"] = []
    # request.session['query_results'] = []
    return render(request, "web/query_start.jinja")


def set_up_sql_query(
    is_scalar: bool, limit_to_five: bool = False, count_only: bool = False
) -> str:
    """
    Create an SQL query for either 3D or scalar data. If limit_to_five,
    restrict to the first five specimens (by id) matching the filters,
    at the database level, instead of fetching every matching row.
    """

    # This is okay to include in publicly-available code (i.e. git), because
    # the database structure diagram is already published on the website anyway.
    # TODO: maybe move this back into the DB?
    # Note we skip variables in 3D SELECT: we're getting all of them.
    select_common = ", ".join(
        [
            "specimen.id AS specimen_id",
            "specimen.hypocode AS hypocode",
            "session.id AS session_id",
            "institute.abbr AS collection_acronym",
            "specimen.catalog_number AS catalog_number",
            "taxon.label AS taxon_label",
            # Show 8164.62000 as 8164.62 and 500.00000 as 500.
            "TRIM(TRAILING '.' FROM TRIM(TRAILING '0' FROM specimen.mass)) AS mass",
            "sex.label AS sex_type",
            'COALESCE(taxonomic_type.taxonomic_type, "") AS taxonomic_type',
            "fossil.label AS fossil_or_extant",
            "captive.captive_or_wild",
            "original.original_or_cast",
            # "age_class.age_class",
            "locality.locality_name",
            "country.country_name",
            "specimen.comments AS specimen_comments",
            "session.comments AS session_comments",
            "observer.researcher_name AS researcher_name",
        ]
    )
    # session.group_id restricts results to groups the requesting user may
    # access (see get_accessible_group_ids); applies to both scalar and 3D.
    where = (
        "WHERE session.group_id IN %s "
        "AND sex.id IN %s AND fossil.id IN %s AND taxon.id IN %s"
    )

    if is_scalar:
        select_start = (
            "SELECT variable.label AS variable_label, "
            "       data_scalar.value AS scalar_value, "
        )
        from_start = " ".join(
            [
                "FROM variable"
                "     JOIN data_scalar"
                "       ON data_scalar.variable_id = variable.id"
                "     JOIN session"
                "       ON data_scalar.session_id = session.id"
            ]
        )
        where += " and variable.id in %s"
    else:
        # Is 3D.
        from_start = " ".join(
            [
                "FROM session",
                "     JOIN data_3d",
                "       ON session.id = data_3d.session_id",
            ]
        )
        select_start = "SELECT DISTINCT specimen.id AS specimen_id,"

    joins = " ".join(
        [
            "JOIN original",
            "  ON session.original_id = original.id",
            "JOIN specimen",
            "  ON session.specimen_id = specimen.id",
            "JOIN taxon",
            "  ON taxon.id = specimen.taxon_id",
            "JOIN sex",
            "  ON sex.id = specimen.sex_id",
            "JOIN fossil",
            "  ON fossil.id = specimen.fossil_id",
            "JOIN institute",
            "  ON institute.id = specimen.institute_id",
            "JOIN captive",
            "  ON captive.id = specimen.captive_id",
            "LEFT JOIN taxonomic_type",  # Some are NULL.
            "  ON taxonomic_type.id = specimen.taxonomic_type_id",
            # "JOIN age_class",
            # "  ON age_class.id = specimen.age_class_id",
            "LEFT JOIN locality",
            "  ON locality.id = specimen.locality_id",
            "LEFT JOIN country",
            "  ON country.id = locality.country_id",
            "JOIN observer",
            "  ON observer.id = session.observer_id",
        ]
    )

    ordering = "ORDER BY `specimen_id` ASC"

    if count_only:
        return f"SELECT COUNT(DISTINCT specimen.id) {from_start} {joins} {where};"

    if limit_to_five:
        # Scalar rows are one-per-variable, so a plain SQL LIMIT on the main
        # query could cut a specimen off mid-variable-list. Instead, limit
        # the specimen ids up front to the first five matching specimens,
        # and restrict the main query to just those ids.
        limiting_subquery = (
            f"SELECT DISTINCT specimen.id {from_start} {joins} {where} "
            "ORDER BY specimen.id ASC LIMIT 5"
        )
        where = (
            f"{where} AND specimen.id IN (SELECT id FROM "
            f"({limiting_subquery}) AS _preview)"
        )

    return f"{select_start} {select_common} {from_start} {joins} {where} {ordering};"


# def query_3d(request: HttpRequest, output_file_type: str) -> HttpResponse:
#     """
#     Set up the 3D query SQL. Do query for metadata. Call get_3D_data to get 3D
#     points. Send results to either Morphologika or GRFND creator and downloader.
#     If preview_only, ignore which_output_type and show metadata preview for top
#     five taxa.
#     Is this used?
#     """

#     preview_only = not user_has_group_access(request.user)

#     request.session["scalar_or_3d"] = "3D"
#     # request.session["output_file_type"] = output_file_type
#     # TODO: Look into doing this all with built-ins, rather than with .raw()
#     # TODO: Move all of this and 3D into db. As it was before, dammit.

#     # This is for cleaner code when composing header row for metadata csv.
#     # First value is field name in DB, second is header name for metadata csv.

#     # This is okay to include in publicly-available code (i.e. git), because
#     # the database structure diagram is already published on the website anyway.
#     # We'll only do metadata search first.

#     sql_query = set_up_sql_query(False, preview_only)

#     # This is a list of all the session that will be returned from the query
#     # so I can send it to `get_3D_data()` for a second query to get the actual data.
#     # I'm using a set because each point is its own line in the output. A list
#     # would have repeated data.
#     sessions = set()

#     with connection.cursor() as cursor:
#         cursor.execute(
#             sql_query,
#             [
#                 get_accessible_group_ids(request.user),
#                 request.session["table_var_select_done"]["sex"],
#                 request.session["table_var_select_done"]["fossil"],
#                 request.session["table_var_select_done"]["taxon"],
#             ],
#         )
#         # Now return all rows as a dictionary object. Note that each variable
#         # name will have its own row, so I'm going to have to jump through some
#         # hoops to get the names out correctly for the table headers in the view.

#         # TODO: There has to be a better way to do that.

#         # Note nice list comprehensions from the Django docs here:
#         columns = [col[0] for col in cursor.description]
#         query_results = [dict(zip(columns, row)) for row in cursor.fetchall()]
#         # Need to get session ids in case file will be downloaded.
#         # Single specimen per session is enforced at DB level.
#         # This won't be used for preview.
#         for item in query_results:
#             sessions.add(item["session_id"])

#     request.session["query"] = sql_query
#     request.session["sessions"] = list(sessions)
#     request.session["3d_metadata"] = query_results

#     context = {
#         "final_sql": sql_query.replace("%s", "{}")
#         .format(
#             request.session["table_var_select_done"]["sex"],
#             request.session["table_var_select_done"]["fossil"],
#             request.session["table_var_select_done"]["taxon"],
#         )
#         .replace("[", "(")
#         .replace("]", ")"),
#         "preview_only": preview_only,
#         "query_results": query_results,
#         "scalar_or_3d": request.session["scalar_or_3d"],
#         "specimen_metadata": get_specimen_metadata(request),
#         "total_specimens": len(
#             query_results
#         ),  # This should be the same as len(request.session['sessions'])
#         "user": request.user.username,
#     }

#     # If it's not a preview I need to get actual data and then send to Morphologika
#     # or GRFND.
#     if not preview_only:
#         query_results = get_3D_data(request)
#         export_3d(request, query_results, output_file_type)
#         # return render(request, 'web/download_success.jinja')

#     return render(request, "web/preview.jinja", context)


def set_up_download(request: HttpRequest) -> Tuple[str, str]:
    """
    Set the newline character, set name of file based on current time.
    Put both in session variable. If it's 3D make 3D output directory.
    """

    # Stupid Windows: we need to make sure the newline is set correctly.
    # Abundance of caution.
    newline_char = "\n"
    user_agent = request.META.get("HTTP_USER_AGENT", "").lower()
    if "win" in user_agent:
        newline_char = "\r\n"
    request.session["newline_char"] = newline_char

    # This for use in download()
    # Reminder: The format of the file name will be yy-mm-dd_hh.mm.ss
    if request.session["scalar_or_3d"] == "3D":
        prefix = "PRIMO_metadata_"
    else:
        prefix = "PRIMO_results_"
    file_to_download = prefix + datetime.now().strftime("%Y-%m-%d_%H.%M.%S") + ".csv"
    directory_name = ""
    if request.session["scalar_or_3d"] == "3D":
        directory_name = "PRIMO_3D_" + datetime.now().strftime("%Y-%m-%d_%H.%M.%S")
        file_to_download = "specimen_metadata.csv"
        mkdir(path.join(settings.DOWNLOAD_ROOT, directory_name))

    return directory_name, file_to_download


def tabulate_scalar(
    query_results: list[dict[str, str]], preview_only: bool
) -> list[Dict[str, str]]:
    """
    Return a list of dictionaries where each dictionary has the keys
    Specimen ID
    Hypocode
    Collection Acronym
    Catalog No.
    Taxon name
    Sex
    Fossil or Extant
    Captive or Wild
    Session Comments
    Specimen Comments
    Locality Name
    Country Name

    query_results must be ordered by specimen_id.
    """
    if not query_results:
        return []
    current_specimen = query_results[0]["specimen_id"]
    output = []
    current_dict = init_query_table("Scalar", query_results[0])
    num_specimens = 1
    for row in query_results:
        # Is this a new specimen? If so need to set up new empty dictionary and
        # append it.
        if row["specimen_id"] == current_specimen:
            current_dict[row["variable_label"]] = row["scalar_value"]
        else:
            num_specimens += 1
            output.append(current_dict)
            current_dict = init_query_table("Scalar", row)
            # This next so we can look up values quickly in view rather than
            # having to do constant conditionals.
            current_dict[row["variable_label"]] = row["scalar_value"]
            current_specimen = row["specimen_id"]
        if preview_only and num_specimens >= 5:
            break
    output.append(current_dict)
    return output
