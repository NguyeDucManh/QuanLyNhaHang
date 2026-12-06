from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [('customers', '0028_restaurant_reviews')]
    operations = [migrations.RenameModel('ShiftRegistration', 'RosterShiftRegistration')]
