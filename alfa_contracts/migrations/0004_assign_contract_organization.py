from django.db import migrations


def assign_existing(apps, schema_editor):
    """Договоры, заведённые до появления организаций, принадлежат организациям
    пользователя alfa (он единственный работал с разделом). Ему же выдаётся право."""
    User = apps.get_model('auth', 'User')
    Contract = apps.get_model('alfa_contracts', 'Contract')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Permission = apps.get_model('auth', 'Permission')

    alfa = User.objects.filter(username='alfa').first()
    if not alfa:
        return
    content_type, _ = ContentType.objects.get_or_create(app_label='alfa_contracts', model='contract')
    permission, _ = Permission.objects.get_or_create(
        content_type=content_type, codename='access_gpd',
        defaults={'name': 'Работа с договорами подряда'},
    )
    alfa.user_permissions.add(permission)

    Profile = apps.get_model('directory', 'Profile')
    profile = Profile.objects.filter(user=alfa).first()
    organization = profile.organizations.order_by('pk').first() if profile else None
    if organization:
        Contract.objects.filter(organization__isnull=True).update(organization=organization)



class Migration(migrations.Migration):

    dependencies = [
        ('alfa_contracts', '0003_contract_organization'),
        ('auth', '0012_alter_user_first_name_max_length'),
        ('contenttypes', '0002_remove_content_type_name'),
    ]

    operations = [
        migrations.RunPython(assign_existing, migrations.RunPython.noop),
    ]
