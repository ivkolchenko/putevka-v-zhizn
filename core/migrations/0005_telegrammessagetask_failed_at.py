from django.db import migrations, models


def backfill_failed_at(apps, schema_editor):
    tasks = apps.get_model("core", "TelegramMessageTask").objects.using(schema_editor.connection.alias)
    tasks.filter(status="FAILED", failed_at__isnull=True).update(failed_at=models.F("updated_at"))


class Migration(migrations.Migration):
    dependencies = [("core", "0004_telegrammessagetask")]

    operations = [
        migrations.AddField(
            model_name="telegrammessagetask",
            name="failed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunPython(backfill_failed_at, migrations.RunPython.noop),
    ]
