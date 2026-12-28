"""Seed the fixed lookup tables, so a database built from migrations has them.

Rows are only added when their id is missing; existing rows are never changed.
"""

from django.db import migrations

LOOKUPS = {
    "Captive": [
        {"id": 1, "captive_or_wild": "captive", "abbr": "c", "comments": None},
        {"id": 2, "captive_or_wild": "wild-caught", "abbr": "w", "comments": None},
        {"id": 3, "captive_or_wild": "probably captive", "abbr": "p", "comments": None},
        {
            "id": 4,
            "captive_or_wild": "wild-caught/fossil",
            "abbr": "wf",
            "comments": "A fossil, so presumed wild-caught.",
        },
        {"id": 9, "captive_or_wild": "unknown", "abbr": "u", "comments": None},
    ],
    "Continent": [
        {"id": 1, "continent_name": "Africa", "comments": ""},
        {"id": 2, "continent_name": "Asia", "comments": ""},
        {"id": 3, "continent_name": "Europe", "comments": ""},
        {"id": 4, "continent_name": "Australia-New Guinea-New Zealand", "comments": ""},
        {"id": 5, "continent_name": "North America", "comments": ""},
        {"id": 6, "continent_name": "South America", "comments": ""},
        {"id": 7, "continent_name": "Oceania", "comments": ""},
        {"id": 9, "continent_name": "Unknown", "comments": ""},
    ],
    "Datatype": [
        {"id": 1, "description": "2d landmark", "data_type": "", "comments": ""},
        {"id": 2, "description": "2d curve", "data_type": "", "comments": "Lines"},
        {"id": 3, "description": "2d point cloud", "data_type": "", "comments": "Area"},
        {"id": 4, "description": "3d landmark", "data_type": "data3d", "comments": ""},
        {
            "id": 5,
            "description": "3d curve",
            "data_type": "data3d",
            "comments": "Lines",
        },
        {
            "id": 6,
            "description": "3d point cloud",
            "data_type": "",
            "comments": "Scanner data",
        },
        {
            "id": 7,
            "description": "distance",
            "data_type": "scalar",
            "comments": "Caliper data, etc.",
        },
        {
            "id": 8,
            "description": "2d image",
            "data_type": "external",
            "comments": "Static image",
        },
        {
            "id": 9,
            "description": "surface",
            "data_type": "external",
            "comments": "Polygons",
        },
        {
            "id": 10,
            "description": "volume",
            "data_type": "external",
            "comments": "CT, MRI, etc.",
        },
        {
            "id": 11,
            "description": "movie",
            "data_type": "",
            "comments": "Animation, etc.",
        },
        {
            "id": 12,
            "description": "virtual environment",
            "data_type": "",
            "comments": "Vrml, etc.",
        },
        {
            "id": 13,
            "description": "dental wear class",
            "data_type": "scalar",
            "comments": "number or letter",
        },
        {
            "id": 14,
            "description": "tooth identifier",
            "data_type": "scalar",
            "comments": "integer 1-9; see uniqueIDs 370, 520 & 536",
        },
        {"id": 15, "description": "text", "data_type": "scalar", "comments": ""},
    ],
    "Fossil": [
        {"id": 1, "label": "fossil", "abbr": "f", "comments": None},
        {"id": 2, "label": "extant", "abbr": "e", "comments": None},
        {"id": 3, "label": "institution", "abbr": "i", "comments": "to locate museums"},
        {
            "id": 4,
            "label": "fossilinst",
            "abbr": "g",
            "comments": "both fossil site and institution",
        },
        {
            "id": 5,
            "label": "fossmod",
            "abbr": "h",
            "comments": "both fossil and modern specimens from site",
        },
    ],
    "Laterality": [
        {"id": 1, "laterality": "left", "abbr": "l", "comments": ""},
        {"id": 2, "laterality": "right", "abbr": "r", "comments": ""},
        {"id": 3, "laterality": "median", "abbr": "m", "comments": ""},
        {"id": 4, "laterality": "transverse", "abbr": "t", "comments": ""},
        {"id": 5, "laterality": "none", "abbr": "n", "comments": ""},
    ],
    "Original": [
        {"id": 1, "original_or_cast": "original", "abbr": "o", "comments": None},
        {"id": 2, "original_or_cast": "cast", "abbr": "c", "comments": None},
    ],
    "Protocol": [
        {
            "id": 1,
            "label": "45 landmark + 15 lines Frost monkey - Microscribe",
            "comments": "variables 1-60",
        },
        {
            "id": 2,
            "label": "47 landmark + 15 lines Singleton Mangabey - Microscribe",
            "comments": "variables 1-62",
        },
        {
            "id": 3,
            "label": "34 landmark + 7 lines Singleton Mandible - Microscribe",
            "comments": "variables 63-103",
        },
        {
            "id": 4,
            "label": "Skull - Caliper - Delson",
            "comments": "variables 104-111, 114-135, 137-222",
        },
        {"id": 5, "label": "Teeth - Caliper - Delson", "comments": "variables 223-539"},
        {
            "id": 6,
            "label": "Postcrania - Caliper - Delson",
            "comments": "variables 540-619",
        },
        {"id": 7, "label": "Minolta 910 LSS", "comments": ""},
        {"id": 8, "label": "Cyber 3030 LSS", "comments": ""},
        {"id": 9, "label": "CT scan - medical", "comments": ""},
        {"id": 10, "label": "CT scan - industrial/micro", "comments": ""},
        {
            "id": 11,
            "label": "45 landmark + 15 lines Frost monkey - from Cyber LSS",
            "comments": "variables 1-60",
        },
        {
            "id": 12,
            "label": "45 landmark + 15 lines Frost monkey - from Minolta LSS",
            "comments": "variables 1-60",
        },
        {
            "id": 13,
            "label": "47 landmark + 15 lines Singleton Mangabey - from Cyber LSS",
            "comments": "variables 1-62",
        },
        {
            "id": 14,
            "label": "47 landmark + 15 lines Singleton Mangabey - from Minolta LSS",
            "comments": "variables 1-62",
        },
        {
            "id": 15,
            "label": "34 landmark + 7 lines Singleton Mandible - from Cyber LSS",
            "comments": "variables 63-103",
        },
        {
            "id": 16,
            "label": "34 landmark + 7 lines Singleton Mandible - from Minolta LSS",
            "comments": "variables 63-103",
        },
        {"id": 17, "label": "Digitized 35 mm photograph - monochrome", "comments": ""},
        {"id": 18, "label": "Digitized 35 mm photograph - color", "comments": ""},
        {"id": 19, "label": "Digital image", "comments": "subset by views??"},
        {"id": 21, "label": "Peburn cranial-Microscribe", "comments": ""},
        {"id": 22, "label": "Breuckmann Optotop HE (L)SS", "comments": ""},
        {"id": 23, "label": "McNulty cranial-Microscribe", "comments": ""},
        {
            "id": 24,
            "label": "Tallman postcranial--Microscribe",
            "comments": "variables 653-737",
        },
        {"id": 25, "label": "Baab cranial-Microscribe", "comments": ""},
        {"id": 26, "label": "Wang cranial-Microscribe", "comments": ""},
        {"id": 27, "label": "Rein postcranial-Microscribe", "comments": ""},
        {"id": 28, "label": "Next Engine", "comments": ""},
    ],
    "Sex": [
        {"id": 1, "label": "male", "abbr": "m", "comments": ""},
        {"id": 2, "label": "female", "abbr": "f", "comments": ""},
        {"id": 3, "label": "male?", "abbr": "m?", "comments": "based on morphology"},
        {"id": 4, "label": "female?", "abbr": "f?", "comments": "based on morphology"},
        {
            "id": 5,
            "label": "possibly male",
            "abbr": "mp",
            "comments": "usually based on size",
        },
        {
            "id": 6,
            "label": "possibly female",
            "abbr": "fp",
            "comments": "usually based on size",
        },
        {"id": 9, "label": "unknown", "abbr": "u", "comments": "or 0 or -"},
    ],
    "TaxonomicRank": [
        {"id": 1, "rank": "Semisuborder"},
        {"id": 2, "rank": "Hyporder"},
        {"id": 3, "rank": "Infraorder"},
        {"id": 4, "rank": "Parvorder"},
        {"id": 5, "rank": "Superfamily"},
        {"id": 6, "rank": "Family"},
        {"id": 7, "rank": "Subfamily"},
        {"id": 8, "rank": "Tribe"},
        {"id": 9, "rank": "Subtribe"},
        {"id": 10, "rank": "Genus"},
        {"id": 11, "rank": "Subgenus"},
        {"id": 12, "rank": "Species"},
        {"id": 13, "rank": "Subspecies"},
        {"id": 14, "rank": "Synonym"},
        {"id": 15, "rank": "Hybrid"},
        {"id": 16, "rank": "Site or regional pop."},
        {"id": 17, "rank": "Class"},
        {"id": 18, "rank": "Superorder"},
        {"id": 19, "rank": "Order"},
        {"id": 20, "rank": "Semiorder"},
        {"id": 21, "rank": "Suborder"},
    ],
    "TaxonomicType": [
        {"id": 1, "taxonomic_type": "holotype", "abbr": "h", "comments": ""},
        {"id": 2, "taxonomic_type": "lectotype", "abbr": "l", "comments": ""},
        {"id": 3, "taxonomic_type": "syntype", "abbr": "s", "comments": ""},
        {"id": 4, "taxonomic_type": "neotype", "abbr": "n", "comments": ""},
        {
            "id": 5,
            "taxonomic_type": "future neotype",
            "abbr": "fn",
            "comments": "Designation of this specimen planned for a later " "date",
        },
        {
            "id": 6,
            "taxonomic_type": "future lectotype",
            "abbr": "fl",
            "comments": "Designation of this specimen planned for a later " "date",
        },
    ],
}


def seed_lookup_tables(apps, schema_editor):
    for model_name, rows in LOOKUPS.items():
        model = apps.get_model("web", model_name)
        for row in rows:
            if not model.objects.filter(pk=row["id"]).exists():
                model.objects.create(**row)


class Migration(migrations.Migration):

    dependencies = [
        ("web", "0021_captive_wild_caught_fossil"),
    ]

    operations = [
        migrations.RunPython(seed_lookup_tables, migrations.RunPython.noop),
    ]
