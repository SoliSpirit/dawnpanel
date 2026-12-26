from django.test import SimpleTestCase
from .bot_navigation import category_group,grouped_categories,product_family,plan_label,plan_tier,tier_plan_label


class BotNavigationTests(SimpleTestCase):
    def test_short_labels_keep_duration_delivery_and_tier_distinctions(self):
        prefix='چت جی‌پی‌تی (ChatGPT) - '
        for suffix,tier,short in [('گو یک‌ماهه','Go','یک‌ماهه'),
                                  ('پلاس یک‌ماهه (آماده)','Plus','یک‌ماهه (آماده)'),
                                  ('پرو ۲۰x یک‌ماهه','Pro','۲۰x یک‌ماهه'),
                                  ('بیزنس یک‌ماهه','Business','یک‌ماهه'),
                                  ('کدکس ۲۵۰۰ کردیت','Codex','۲۵۰۰ کردیت')]:
            self.assertEqual(plan_label(prefix+suffix),suffix)
            self.assertEqual(plan_tier(prefix+suffix),tier)
            self.assertEqual(tier_plan_label(prefix+suffix),short)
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

    def test_customer_submenus_have_one_bottom_back_button(self):
        import ast
        from pathlib import Path
        from types import SimpleNamespace
        from django.conf import settings
        from .bot_navigation import GROUPS
        tree=ast.parse((Path(settings.BASE_DIR)/'telegram/dawnpanel.py').read_text())
        names={'get_categories_inline_keyboard','get_products_inline_keyboard'}
        functions=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in names]
        rows=[(10,'ری‌اکشن ویژه','',0,True,None,'telegram')]
        namespace={
            'get_shop_categories':lambda:rows,
            'get_category_products':lambda pk:[(99,pk,'محصول نمونه')],
            'grouped_categories':grouped_categories,'GROUPS':GROUPS,'product_family':product_family,
            'customer_text':lambda value:value,
            'InlineKeyboardButton':lambda text,callback_data:SimpleNamespace(text=text,callback_data=callback_data),
            'InlineKeyboardMarkup':lambda keyboard:keyboard,
        }
        exec(compile(ast.Module(body=functions,type_ignores=[]),'bot-navigation-test','exec'),namespace)
        submenu=namespace['get_categories_inline_keyboard']('telegram')
        products=namespace['get_products_inline_keyboard'](10)
        self.assertEqual(submenu[-1][0].callback_data,'back_to_categories')
        self.assertEqual(products[-1][0].callback_data,'shopgroup_telegram')
        self.assertIn('بازگشت',products[-1][0].text)
        self.assertEqual(sum('بازگشت' in b.text for row in submenu for b in row),1)
        self.assertEqual(sum('بازگشت' in b.text for row in products for b in row),1)

    def test_service_labels_are_short_and_headings_escape_html(self):
        from .bot_navigation import service_label,menu_heading
        self.assertEqual(service_label('ویندوز (Windows 11 Pro)'),'🪟 ویندوز')
        self.assertEqual(service_label('چت جی‌پی‌تی (ChatGPT)'),'🧠 چت جی‌پی‌تی')
        self.assertIn('&lt;سرویس&gt;',menu_heading('<سرویس>'))

    def test_price_keyboard_is_not_called_on_bot_event_loop(self):
        import ast
        from pathlib import Path
        from django.conf import settings
        tree=ast.parse((Path(settings.BASE_DIR)/'telegram/dawnpanel.py').read_text())
        handler=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef)
                     and n.name=='handle_all_inline_callbacks')
        direct=[n for n in ast.walk(handler) if isinstance(n,ast.Call)
                and isinstance(n.func,ast.Name) and n.func.id=='get_products_inline_keyboard']
        self.assertEqual(direct,[])
        threaded=[n for n in ast.walk(handler) if isinstance(n,ast.Call)
                  and isinstance(n.func,ast.Attribute) and n.func.attr=='to_thread'
                  and n.args and isinstance(n.args[0],ast.Name)
                  and n.args[0].id=='get_products_inline_keyboard']
        self.assertEqual(len(threaded),3)
