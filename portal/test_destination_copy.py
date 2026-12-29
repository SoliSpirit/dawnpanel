from django.test import SimpleTestCase
from .destination_copy import destination_prompt


class DestinationCopyTests(SimpleTestCase):
    def test_paid_reactions_request_post_not_account(self):
        for name in ('ری اکشن ستاره ⭐️ ( پولی ) پست کانال','ری‌اکشن ❤️'):
            prompt=destination_prompt(name,'telegram')
            self.assertIn('https://t.me/channel/123',prompt)
            self.assertIn('واکنش‌های پست باید باز باشند',prompt)
            self.assertIn('آیدی اکانت',prompt)

    def test_other_destinations_are_not_guessed_as_posts(self):
        self.assertIn('لینک گروه',destination_prompt('ممبر گروه تلگرام','telegram'))
        self.assertIsNone(destination_prompt('تلگرام استارز','telegram'))
        self.assertIsNone(destination_prompt('ChatGPT','ai'))
