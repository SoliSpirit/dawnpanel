import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('portal', '0030_journal_search_settings')]
    operations = [
        migrations.CreateModel(
            name='ProductPageCopy',
            fields=[
                ('product', models.OneToOneField(db_constraint=False, on_delete=django.db.models.deletion.CASCADE,
                    primary_key=True, related_name='page_copy', serialize=False, to='portal.product')),
                ('heading', models.CharField(blank=True, max_length=110, verbose_name='عنوان صفحه و جست‌وجو')),
                ('intro', models.CharField(blank=True, max_length=160, verbose_name='معرفی همین پلن')),
                ('buying_note', models.CharField(blank=True, max_length=420, verbose_name='نکتهٔ پیش از انتخاب')),
                ('guide', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                    to='portal.post', verbose_name='راهنمای مرتبط مجله')),
            ],
            options={'default_permissions': ()},
        ),
    ]
