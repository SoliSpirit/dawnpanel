from django.test import SimpleTestCase
from .bot_product_card import product_card


class ProductCardTests(SimpleTestCase):
    def test_real_terms_are_preserved_and_html_escaped(self):
        card=product_card('Plus <نمونه>','💰 ۱۰۰ تومان','مزایا\nیک ماه\nشرایط گارانتی:\nتعویض طبق شرایط',note='فقط وب')
        self.assertIn('&lt;نمونه&gt;',card)
        self.assertIn('🛡 <b>شرایط گارانتی</b>',card)
        self.assertIn('تعویض طبق شرایط',card)
        self.assertIn('فقط وب',card)
        self.assertNotIn('تحویل فوری',card)

    def test_long_content_keeps_message_bounded(self):
        card=product_card('نام','قیمت','متن بلند '*1000)
        self.assertLess(len(card),4096)
        self.assertIn('شرایط کامل',card)
