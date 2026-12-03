"""Customer-facing copy. Keep the merchant's source text and supplier evidence intact."""
import re

from .service_art import SERVICE_TITLES
from .customer_copy import customer_text


# Match the reference import's header AND its numbered, pipe-delimited price row.
# Other paragraphs, including merchant-written prices or conditions, are not quotes to strip.
_REFERENCE = re.compile(r'\Aشناسه خدمت در سایت قبلی:\s*#(\d+)؛\s*')
_NUMBER = r'[\d٬,]+'
_OLD_TERMS = re.compile(
    rf'#(\d+)\s*\|\s*(.+?)\s*\|\s*حداقل\s+{_NUMBER}\s*/\s*حداکثر\s+{_NUMBER}'
    rf'\s*\|\s*{_NUMBER}\s+تومان\s*\|\s*هر\s+{_NUMBER}\s*'
)
_SUPPLIER_CHECKOUT = re.compile(
    r'(?m)^نحوه فعال‌سازی و تحویل\s+پلن دلخواه را انتخاب و سفارش را ثبت و پرداخت کنید\.\s+'
    r'در صورت نیاز، اطلاعات لازم را طبق راهنما از پنل کاربری ارسال کنید\.\s+'
    r'تیم پریم استور در کوتاه‌ترین زمان اشتراک را فعال می‌کند و وضعیت سفارش را از پنل دنبال می‌کنید\.[ \t\r]*$'
)


# These reference rows have names and order bounds, but no delivery copy. Use
# only the destination identified by the reviewed title, never infer a lead time.
_DESTINATIONS = (
    ('rubika', range(50,56), 'لینک کانال روبیکا', 'برای سفارش ممبر، لینک یا شناسهٔ کانال روبیکایی را وارد کنید که اعضا باید به آن اضافه شوند.'),
    ('rubika', range(56,62), 'لینک گروه روبیکا', 'این خدمت برای گروه روبیکا است. پیش از ثبت سفارش، بررسی کنید لینک مقصد مربوط به گروه باشد، نه کانال.'),
    ('rubika', range(62,66), 'لینک یا شناسهٔ پیج روبینو', 'صفحهٔ مقصد را در روبینو باز کنید و لینک یا شناسهٔ همان پیج را برای سفارش فالوور وارد کنید.'),
    ('rubika', (70,71,73,74,75), 'مقصد بازدید در روبیکا', 'این انتخاب برای پست‌های آخر کانال روبیکا است. کانال مقصد و تعداد پست‌های درج‌شده در نام خدمت را بررسی کنید.'),
    ('rubika', (72,), 'لینک پست روبیکا', 'برای بازدید پست دلخواه، لینک همان پست کانال روبیکا را در فرم سفارش وارد کنید.'),
    ('rubika', (76,), 'لینک پست روبینو', 'این انتخاب برای لایک یک پست روبینو است. لینک همان پست را وارد کنید، نه آدرس صفحهٔ اصلی پیج.'),
    ('rubika', range(77,88), 'لینک پست مقصد در روبیکا', 'پست مقصد در روبیکا را مشخص کنید. ایموجی یا مجموعهٔ ایموجی‌های نام محصول، واکنش انتخاب‌شدهٔ شماست.'),
    ('rubika', (88,), 'مقصد استوری در روبیکا', 'استوری مقصد در روبیکا را مشخص کنید و پیش از ثبت سفارش، در دسترس بودن آن را بررسی کنید.'),
    ('bale', (66,67), 'لینک پست کانال بله', 'این بسته برای واکنش به پست کانال بله است. پست مقصد و ایموجی‌های بستهٔ انتخابی را بررسی کنید.'),
    ('bale', (68,69), 'مقصد بازدید در بله', 'این انتخاب برای پست‌های آخر کانال بله است. کانال مقصد و تعداد پست‌های درج‌شده در نام خدمت را بررسی کنید.'),
)
_GUIDES = {(platform,pk): (label,note) for platform,ids,label,note in _DESTINATIONS for pk in ids}


def destination_guide(product):
    guide = _GUIDES.get((product.platform,product.pk))
    if guide and SERVICE_TITLES[product.platform].get(product.pk)==product.name:
        return guide
    return None


def product_copy(product):
    text=(product.description or '').strip()
    header=_REFERENCE.match(text)
    if header:
        row,_,rest=text[header.end():].partition('\n')
        terms=_OLD_TERMS.fullmatch(row)
        if terms and terms[1]==header[1]:
            row=re.sub(rf'\s*\({_NUMBER}\s+تومان\)', '', terms[2]).replace('|','·')
        text=(row+'\n'+rest).strip()
    if text:
        return customer_text(_SUPPLIER_CHECKOUT.sub('ثبت و پیگیری در دان‌پنل\nپس از ثبت سفارش، وضعیت آن را از بخش «سفارش‌های من» در همین سایت پیگیری کنید.',text))
    if product.need_link and (guide:=destination_guide(product)):
        return guide[1]
    return 'برای اطلاع از شرایط تحویل این محصول، پیش از ثبت سفارش با پشتیبانی دان‌پنل هماهنگ کنید.'


_PRIVATE_HANDOFF={
    'برای فعال‌سازی لازم است ایمیل و رمز اکانت اسپاتیفای خود را وارد کنید.':
        'روش فعال‌سازی روی حساب اسپاتیفای را پیش از پرداخت بررسی کنید. رمز یا کد ورود را در فرم سفارش ننویسید.',
    'فعال‌سازی با ورود به اکانت شما: موقع خرید ایمیل، رمز و کلید دومرحله‌ای (Authenticator) جیمیل رو وارد می‌کنید و چت‌ها و فایل‌هاتون سر جاش می‌مونه.':
        'این انتخاب برای حساب شخصی گوگل معرفی شده است. رمز، کد یا کلید دومرحله‌ای را در فرم سفارش وارد نکنید؛ روش فعال‌سازی را پیش از خرید بررسی کنید.',
    'فعال‌سازی از طریق سشن اکانت':
        'پیش از خرید، روش فعال‌سازی روی حساب شخصی را بررسی کنید. اطلاعات نشست حساب یا کد ورود را در فرم سفارش وارد نکنید.',
}


def plan_details(product,family):
    """Keep supplier evidence/merchant terms; its checkout isn't our order form."""
    text=product_copy(product)
    if not family.imported:return text
    return '\n'.join(_PRIVATE_HANDOFF.get(line.strip(),line) for line in text.split('\n'))
