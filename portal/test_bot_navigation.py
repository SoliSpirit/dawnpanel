from django.test import SimpleTestCase
from .bot_navigation import category_group,grouped_categories


class BotNavigationTests(SimpleTestCase):
    def test_platform_and_subscription_groups(self):
        for name,key in [('ChatGPT','ai'),('Gemini','ai'),('هوش مصنوعی','ai'),
                         ('⭐ پرمیوم تلگرام','telegram'),('استارز ربات','telegram'),
                         ('خدمات روبیکا','rubika'),('خدمات ایتا','eitaa'),
                         ('خدمات بله','bale'),('طراحی و تدوین','design'),
                         ('موسیقی','music'),('سرویس جدید','other')]:
            with self.subTest(name=name):self.assertEqual(category_group(name),key)

    def test_each_category_keeps_identity_and_appears_once(self):
        rows=[(1,'پرمیوم تلگرام','⭐'),(2,'ChatGPT',''),(3,'سرویس تازه','')]
        groups=grouped_categories(rows)
        self.assertEqual(groups['telegram'],[rows[0]])
        self.assertEqual(groups['ai'],[rows[1]])
        self.assertEqual(groups['other'],[rows[2]])
        self.assertEqual(sum(map(len,groups.values())),len(rows))

    def test_platform_metadata_groups_ambiguous_service_names(self):
        self.assertEqual(category_group('ری‌اکشن ویژه','telegram'),'telegram')
        self.assertEqual(category_group('خدمات انحصاری','telegram'),'telegram')
        self.assertEqual(category_group('سیستم‌عامل و نرم‌افزار'),'software')
        self.assertEqual(category_group('آموزش و مهارت'),'learning')
        self.assertEqual(category_group('برنامه‌نویسی و توسعه'),'tools')
