"""Presentation-only customer shop navigation; never changes product identity."""

GROUPS=(
    ('ai','🤖 هوش مصنوعی'),
    ('telegram','✈️ تلگرام'),
    ('rubika','💠 روبیکا'),
    ('eitaa','🟠 ایتا'),
    ('bale','💚 بله'),
    ('design','🎨 طراحی و تدوین'),
    ('music','🎵 موسیقی و صدا'),
    ('other','🛍 سایر اشتراک‌ها'),
)


def category_group(name):
    text=str(name).casefold().replace('\u200c',' ')
    for key,words in (
        ('ai',('هوش مصنوعی','chatgpt','chat gpt','gemini','claude','چت جی','جمینای','کلود')),
        ('rubika',('روبیکا',)),('eitaa',('ایتا',)),('bale',('بله',)),
        ('telegram',('تلگرام','استارز','stars','premium','پرمیوم','پریمیوم')),
        ('design',('طراحی','تدوین','فیگما','figma')),
        ('music',('موزیک','موسیقی','اسپاتیفای','spotify')),
    ):
        if any(word in text for word in words):return key
    return 'other'


def grouped_categories(categories):
    result={key:[] for key,_ in GROUPS}
    for category in categories:
        result[category_group(category[1])].append(category)
    return result
