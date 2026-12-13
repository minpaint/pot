from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('directory', '0084_add_position_conducts_introductory_briefing'),
    ]

    operations = [
        migrations.AddField(
            model_name='commissionmember',
            name='last_knowledge_check_date',
            field=models.DateField(blank=True, null=True, verbose_name='Дата проверки знаний'),
        ),
    ]
