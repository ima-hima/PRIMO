"""
Compare tooth or skull data in the database with an upload of it, specimen by specimen.

The upload replaces all the data of its kind, and session and measurement ids are
renumbered every time, so ids can't say what changed. Instead each measurement
is identified by what it measures:

    (specimen, observer, group, original/cast, variable)

and the values under each key are compared. Nothing here writes to the database.
"""

import csv
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from typing import Any

# Tooth sessions are everything but skull sessions (alias s on the session table).

# The first this many differences are listed for each changed specimen.
_DIFFS_PER_SPECIMEN = 3

Key = tuple[str, str, str, str, str]


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def normalise_value(value: str) -> str:
    """Numbers compare as numbers (6.30 equals 6.3); anything else as text."""
    value = value.strip()
    try:
        number = Decimal(value)
    except InvalidOperation:
        return value
    if not number.is_finite():
        return value
    return format(number.normalize(), "f")


def _by_number(ids: Any) -> list[str]:
    return sorted(ids, key=lambda i: (not i.isdigit(), int(i) if i.isdigit() else 0, i))


def _without(items: list[tuple[str, str]], remove: Counter) -> list[tuple[str, str]]:
    """The (value, observer) items left after taking out the values in remove."""
    remaining = Counter(remove)
    kept = []
    for value, observer in items:
        if remaining[value] > 0:
            remaining[value] -= 1
        else:
            kept.append((value, observer))
    return kept


def compare_scalar_data(
    cursor: Any,
    sess_path: str,
    scalar_path: str,
    skipped_session_ids: set[str],
    sessions_condition: str,
) -> dict[str, Any]:
    """
    Describe how the upload differs from the database's data of the same kind.
    sessions_condition is the SQL that picks those sessions out.
    """
    with open(sess_path, newline="") as f:
        all_sess = list(csv.DictReader(f))
    with open(scalar_path, newline="") as f:
        scalars = list(csv.DictReader(f))
    sess = [r for r in all_sess if r["id"] not in skipped_session_ids]

    # --- names, so that lists can say more than an id ---
    file_hypo = {r["specimen_id"]: r.get("hypocode", "").strip() for r in all_sess}
    cursor.execute("SELECT id, hypocode FROM specimen")
    db_hypo = {str(i): _text(h).strip() for i, h in cursor.fetchall()}
    cursor.execute("SELECT id, label FROM variable")
    variable_label = {str(i): _text(label) for i, label in cursor.fetchall()}

    def specimen_name(spec: str) -> str:
        hypo = file_hypo.get(spec) or db_hypo.get(spec, "")
        return f"{spec} ({hypo})" if hypo else spec

    def variable_name(var: str) -> str:
        label = variable_label.get(var, "")
        return f"variable {var} ({label})" if label else f"variable {var}"

    # --- the database's measurements and sessions ---
    db_values: dict[Key, list[str]] = defaultdict(list)
    cursor.execute(
        "SELECT s.specimen_id, s.observer_id, s.group_id, s.original_id,"
        " d.variable_id, d.value FROM session s"
        f" JOIN data_scalar d ON d.session_id = s.id WHERE {sessions_condition}"
    )
    for spec, obs, grp, orig, var, value in cursor.fetchall():
        key = (_text(spec), _text(obs), _text(grp), _text(orig), _text(var))
        db_values[key].append(normalise_value(_text(value)))
    db_sessions: dict[tuple[str, str, str, str], list[tuple[str, str]]] = defaultdict(
        list
    )
    db_specimens: set[str] = set()
    cursor.execute(
        "SELECT s.specimen_id, s.observer_id, s.group_id, s.original_id,"
        f" s.protocol_id, s.comments FROM session s WHERE {sessions_condition}"
    )
    for spec, obs, grp, orig, proto, comments in cursor.fetchall():
        db_specimens.add(_text(spec))
        db_sessions[(_text(spec), _text(obs), _text(grp), _text(orig))].append(
            (_text(proto), _text(comments))
        )

    # --- the upload's measurements and sessions ---
    by_session = {r["id"]: r for r in sess}
    new_values: dict[Key, list[str]] = defaultdict(list)
    for r in scalars:
        s = by_session.get(r["session_id"])
        if s is not None:
            key = (
                s["specimen_id"],
                s["observer_id"],
                s["group_id"],
                s["original_id"],
                r["variable_id"],
            )
            new_values[key].append(normalise_value(r["value"]))
    new_sessions: dict[tuple[str, str, str, str], list[tuple[str, str]]] = defaultdict(
        list
    )
    for r in sess:
        new_sessions[
            (r["specimen_id"], r["observer_id"], r["group_id"], r["original_id"])
        ].append((r["protocol_id"], r["comments"]))
    file_specimens = {r["specimen_id"] for r in sess}

    # --- measurements ---
    # Pass 1: equal values under the same observer, group and original/cast.
    totals: Counter = Counter()
    left: dict[tuple[str, str], tuple[list, list]] = defaultdict(lambda: ([], []))
    for key in set(db_values) | set(new_values):
        old, new = Counter(db_values.get(key, [])), Counter(new_values.get(key, []))
        common = old & new
        totals["unchanged"] += sum(common.values())
        spec, obs, _, _, var = key
        olds, news = left[(spec, var)]
        olds += [(v, obs) for v in sorted((old - common).elements())]
        news += [(v, obs) for v in sorted((new - common).elements())]

    # Pass 2: what is left for a specimen's variable. Equal values were moved to
    # another observer, group or original/cast. The rest are paired off as
    # updates, and any extras are inserted or deleted.
    changed_specimens: dict[str, list[str]] = defaultdict(list)
    reassigned_by_specimen: Counter = Counter()
    for (spec, var), (olds, news) in left.items():
        common = Counter(v for v, _ in olds) & Counter(v for v, _ in news)
        olds, news = _without(olds, common), _without(news, common)
        pairs = list(zip(olds, news))
        totals["reassigned"] += sum(common.values())
        totals["updated"] += len(pairs)
        totals["inserted"] += len(news) - len(pairs)
        totals["deleted"] += len(olds) - len(pairs)
        if spec in db_specimens and spec in file_specimens:
            reassigned_by_specimen[spec] += sum(common.values())
            for (old_value, _), (new_value, obs) in pairs:
                changed_specimens[spec].append(
                    f"{variable_name(var)} (observer {obs}): "
                    f"{old_value} -> {new_value}"
                )
            if len(news) > len(pairs):
                changed_specimens[spec].append(
                    f"{variable_name(var)}: {len(news) - len(pairs)} added"
                )
            if len(olds) > len(pairs):
                changed_specimens[spec].append(
                    f"{variable_name(var)}: {len(olds) - len(pairs)} removed"
                )
    both = db_specimens & file_specimens
    updated_lines = []
    for spec in _by_number(changed_specimens):
        diffs = changed_specimens[spec]
        more = len(diffs) - _DIFFS_PER_SPECIMEN
        shown = "; ".join(diffs[:_DIFFS_PER_SPECIMEN])
        updated_lines.append(
            f"{specimen_name(spec)}: {shown}"
            + (f"; and {more} more" if more > 0 else "")
        )
    reassigned_lines = [
        f"{specimen_name(spec)}: {reassigned_by_specimen[spec]} measurement(s)"
        for spec in _by_number(reassigned_by_specimen)
        if reassigned_by_specimen[spec]
    ]

    # --- sessions present on both sides with one session each ---
    protocol_changed = comments_changed = 0
    for session_key, old_group in db_sessions.items():
        new_group = new_sessions.get(session_key)
        if new_group and len(old_group) == 1 and len(new_group) == 1:
            protocol_changed += old_group[0][0] != new_group[0][0]
            comments_changed += old_group[0][1] != new_group[0][1]

    # --- hypocodes: swapped, mismatched and renumbered specimens ---
    mismatched = {
        spec: (file_hypo[spec], db_hypo[spec])
        for spec in file_hypo
        if file_hypo[spec] and db_hypo.get(spec) and file_hypo[spec] != db_hypo[spec]
    }
    id_of_db_hypo = defaultdict(list)
    for spec, hypo in db_hypo.items():
        if hypo:
            id_of_db_hypo[hypo].append(spec)
    swapped: list[str] = []
    in_a_swap: set[str] = set()
    for spec in _by_number(mismatched):
        file_h, db_h = mismatched[spec]
        for other in id_of_db_hypo.get(file_h, []):
            if (
                other in mismatched
                and other > spec
                and mismatched[other] == (db_h, file_h)
            ):
                swapped.append(
                    f"{spec} and {other}: the file has {file_h} under {spec} and "
                    f"{db_h} under {other}, the reverse of the database."
                )
                in_a_swap.update((spec, other))
    mismatch_lines = [
        f"{spec}: the file says {mismatched[spec][0]}, the database says "
        f"{mismatched[spec][1]}."
        for spec in _by_number(mismatched)
        if spec not in in_a_swap
    ]
    ids_by_file_hypo = defaultdict(list)
    for spec, hypo in file_hypo.items():
        if hypo:
            ids_by_file_hypo[hypo].append(spec)
    renumbered = []
    for spec in _by_number(db_specimens - file_specimens):
        hypo = db_hypo.get(spec, "")
        new_ids = [i for i in ids_by_file_hypo.get(hypo, []) if i != spec]
        if hypo and new_ids:
            renumbered.append(
                f"{spec} ({hypo}) is in the file as {', '.join(_by_number(new_ids))}."
            )

    id_changes = swapped + mismatch_lines + renumbered
    touched = set(changed_specimens) | {
        spec for spec, count in reassigned_by_specimen.items() if count
    }
    return {
        "specimens": {
            "unchanged": len(both - touched),
            "id_changes": len(mismatched) + len(renumbered),
            "updated": len(changed_specimens),
            "reassigned": len(reassigned_lines),
            "new": len(file_specimens - db_specimens),
            "removed": len(db_specimens - file_specimens),
        },
        "measurements": dict(
            {
                "unchanged": 0,
                "reassigned": 0,
                "updated": 0,
                "inserted": 0,
                "deleted": 0,
            },
            **totals,
        ),
        "sessions": {
            "protocol_changed": protocol_changed,
            "comments_changed": comments_changed,
        },
        "id_changes": id_changes,
        "updated_specimens": updated_lines,
        "reassigned_specimens": reassigned_lines,
        "new_specimens": [
            specimen_name(spec) for spec in _by_number(file_specimens - db_specimens)
        ],
        "removed_specimens": [
            specimen_name(spec) if spec in db_hypo else f"{spec} (no specimen record)"
            for spec in _by_number(db_specimens - file_specimens)
        ],
        "swapped": swapped,
    }
