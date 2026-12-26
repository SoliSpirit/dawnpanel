"""Telegram HTML presentation, without inventing delivery or warranty terms."""
from html import escape


def product_card(name,price,description,*,note='',minimum=1,maximum=1):
    lines=[f'🏅 <b>{escape(name)}</b>',price]
    if minimum!=1 or maximum!=1:
        lines.append(f'📦 تعداد سفارش: از {minimum:,}'+(f' تا {maximum:,}' if maximum else '')+' عدد')
    lines.extend(['','📕 <b>توضیحات محصول</b>'])
    text=str(description or '').strip()
    # Keep every paragraph and condition; only decorate standalone headings.
    rendered=[]
    headings={'مزایا':'✨','امکانات':'✨','نکات مهم':'📌','شرایط گارانتی':'🛡','مراحل':'📋',
              'نحوه فعال‌سازی':'📋','نحوه تحویل':'📦'}
    for line in text.splitlines():
        clean=line.strip()
        key=clean.rstrip(':：')
        rendered.append(f'{headings[key]} <b>{escape(key)}</b>' if key in headings else escape(clean))
    body='\n'.join(rendered) or 'شرایط تحویل را پیش از خرید از پشتیبانی بپرسید.'
    # Leave room for price, limits, notes and Telegram's message ceiling.
    if len(body)>2600:
        body=escape(text[:1900])+'\n…\nبرای خواندن شرایط کامل، صفحهٔ محصول در سایت را ببینید.'
    lines.append(body)
    if note:lines.extend(['','📌 <b>نکتهٔ پیش از خرید</b>',escape(str(note)[:400])])
    lines.extend(['','⏳ آماده‌سازی و تحویل سفارش ممکن است تا ۲۴ ساعت زمان ببرد؛ شرایط اختصاصی همین محصول را هم بررسی کنید.',
                  '🔐 رمز، کد ورود یا اطلاعات نشست حساب را در فرم سفارش ارسال نکنید.',
                  '💳 مبلغ نهایی را پیش از تأیید پرداخت بررسی کنید.'])
    return '\n'.join(lines)
