from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("scholar_form", "0006_userpersonaldata_accepted_at"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="userpersonaldata",
            options={
                "verbose_name": "Персональные данные",
                "verbose_name_plural": "Персональные данные",
                "permissions": [
                    ("export_userpersonaldata", "Может выгружать принятые персональные данные"),
                ],
            },
        ),
    ]
