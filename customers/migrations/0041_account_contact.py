from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('customers', '0040_booking_table_group'), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [migrations.CreateModel(
        name='AccountContact',
        fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('phone', models.CharField('Số điện thoại', max_length=11, unique=True, null=True, blank=True)),
            ('user', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE,
                                        related_name='account_contact', to=settings.AUTH_USER_MODEL)),
        ],
        options={'constraints': [models.CheckConstraint(
            condition=models.Q(phone__isnull=True) | models.Q(phone__regex=r'^0[1-9][0-9]{8,9}$'),
            name='account_contact_phone_normalized',
        )]},
    )]
