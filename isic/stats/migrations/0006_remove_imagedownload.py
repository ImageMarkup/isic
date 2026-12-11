from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("stats", "0001_squashed_0005_remove_searchquery"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="imagedownload",
            name="download_occurred_before_tracking",
        ),
        migrations.RemoveConstraint(
            model_name="imagedownload",
            name="unique_request_id",
        ),
        migrations.DeleteModel(
            name="LastEnqueuedS3Log",
        ),
        migrations.DeleteModel(
            name="ImageDownload",
        ),
    ]
