"""Specific destination wording, only for services whose title identifies it."""
import re
import unicodedata

GENERIC_PROMPTS=frozenset((
    '',
    'اطلاعات لازم برای تحویل را مطابق توضیحات محصول وارد کنید؛ رمز و کد ورود ارسال نکنید.',
    '🔗 لینک کانال/گروه خود را ارسال کنید:',
))


def destination_prompt(name,platform):
    text=unicodedata.normalize('NFKC',str(name)).replace('\u200c',' ').replace('ي','ی').replace('ك','ک')
    text=' '.join(re.findall(r'[^\W_]+',text))
    if platform=='telegram':
        post_service=any(word in text for word in ('ری اکشن','ریاکشن','شیر پست','بازدید تک پست'))
        if ('بازدید پست' in text and not any(w in text for w in ('آخر','اخر'))):post_service=True
        if post_service:
            return ('🔗 لینک همان پست در کانال عمومی تلگرام را ارسال کنید.\n'
                    'مثال: https://t.me/channel/123\n'
                    '⚠️ لینک کانال به‌تنهایی، آیدی اکانت یا آیدی عددی را نفرستید.\n'
                    'برای سفارش ری‌اکشن، واکنش‌های پست باید باز باشند.' if 'اکشن' in text else
                    '🔗 لینک همان پست در کانال عمومی تلگرام را ارسال کنید.\n'
                    'مثال: https://t.me/channel/123\n⚠️ آیدی اکانت یا لینک کانال به‌تنهایی کافی نیست.')
        if 'گروه' in text and 'کانال' not in text:
            return '🔗 لینک گروه تلگرامِ مقصد سفارش را ارسال کنید؛ لینک پست یا آیدی حساب شخصی نفرستید.'
        if 'کانال' in text and not any(w in text for w in ('قدیمی','قرعه')):
            return '🔗 لینک کانال تلگرامِ مقصد سفارش را ارسال کنید؛ آیدی حساب شخصی نفرستید.'
    return None
