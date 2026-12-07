from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("web", "0017_add_institute_locality_fk"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="country",
            name="abbr",
        ),
    ]
