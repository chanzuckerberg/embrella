from django.db import migrations

# Frozen copy of the aretomo3 schema key, so later renames can't change this backfill.
TILT_OFFSET = "tilt_offset"


def bool_to_int(apps, schema_editor):
    """
    AreTomo3 tilt_offset changed from boolean to -TiltCor mode (-1/0/1).

    e.g. {"tilt_offset": true} -> {"tilt_offset": 1}
    """
    ParameterDefaults = apps.get_model("processes", "ParameterDefaults")

    for row in ParameterDefaults.objects.all():
        value = (row.values or {}).get(TILT_OFFSET)
        if not isinstance(value, bool):
            continue

        row.values[TILT_OFFSET] = int(value)
        row.save(update_fields=["values"])


class Migration(migrations.Migration):
    dependencies = [
        ("processes", "0055_procrunlink"),
    ]

    # Reverse is a no-op: the old boolean schema treated 1/0 the same as true/false
    operations = [
        migrations.RunPython(bool_to_int, migrations.RunPython.noop),
    ]
