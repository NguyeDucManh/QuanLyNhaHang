import uuid

import django.db.models.deletion
from django.db import migrations, models


def populate_table_tokens(apps, schema_editor):
    tables = apps.get_model('customers', 'RestaurantTable').objects.using(schema_editor.connection.alias)
    for pk in tables.filter(qr_token__isnull=True).values_list('pk', flat=True).iterator():
        tables.filter(pk=pk).update(qr_token=uuid.uuid4())


class Migration(migrations.Migration):
    dependencies = [('customers', '0026_recipe_reference')]

    operations = [
        migrations.AddField(
            model_name='restauranttable',
            name='qr_token',
            field=models.UUIDField(editable=False, null=True, unique=True),
        ),
        migrations.RunPython(populate_table_tokens, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='restauranttable',
            name='qr_token',
            field=models.UUIDField(default=uuid.uuid4, editable=False, null=True, unique=True),
        ),
        migrations.CreateModel(
            name='TableOrderSubmission',
            fields=[
                ('request_key', models.UUIDField(editable=False, primary_key=True, serialize=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('order', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='table_qr_submissions', to='customers.order')),
            ],
            options={'default_permissions': ()},
        ),
    ]
