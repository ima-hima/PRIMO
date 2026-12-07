from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("web", "0015_add_updated_at_to_session"),
    ]

    operations = [
        migrations.RunSQL(
            sql="""
                ALTER TABLE institute
                ADD CONSTRAINT institute_locality_fk
                FOREIGN KEY (locality_id) REFERENCES locality(id);
            """,
            reverse_sql="""
                ALTER TABLE institute
                DROP FOREIGN KEY institute_locality_fk;
            """,
        ),
    ]
