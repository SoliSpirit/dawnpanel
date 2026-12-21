"""Presentation-only customer shop navigation; never changes product identity."""

GROUPS=(
    ('ai','🤖 هوش مصنوعی'),
    ('premium','💎 اکانت‌های پریمیوم'),
    ('learning','🌤 آموزش و سرگرمی'),
    ('telegram','✈️ تلگرام'),
    ('rubika','💠 روبیکا'),
    ('eitaa','🟠 ایتا'),
    ('bale','💚 بله'),
    ('design','🎨 طراحی و تدوین'),
    ('music','🎵 موسیقی و صدا'),
    ('software','🔗 سیستم‌عامل و لایسنس'),
    ('tools','🧰 ابزارهای حرفه‌ای'),
    ('other','🛍 سایر خدمات'),
)


def category_group(name,platform=''):
    text=str(name).casefold().replace('\u200c',' ')
    if platform in ('rubika','eitaa','bale','telegram'):return platform
    for key,words in (
        ('ai',('هوش مصنوعی','chatgpt','chat gpt','gemini','claude','چت جی','جمینای','کلود')),
        ('rubika',('روبیکا',)),('eitaa',('ایتا',)),('bale',('بله',)),
        ('telegram',('تلگرام','استارز','stars','premium','پرمیوم','پریمیوم')),
        ('design',('طراحی','تدوین','فیگما','figma')),
        ('music',('موزیک','موسیقی','اسپاتیفای','spotify')),
        ('software',('سیستم عامل','نرم افزار','لایسنس')),
        ('learning',('آموزش','فیلم','ویدیو','سرگرمی')),
        ('tools',('برنامه نویسی','بهره وری','کسب وکار')),
        ('premium',('شبکه های اجتماعی',)),
    ):
        if any(word in text for word in words):return key
    return 'other'


def grouped_categories(categories):
    result={key:[] for key,_ in GROUPS}
    for category in categories:
        result[category_group(category[1],category[-1] if len(category)>6 else '')].append(category)
    return result


def product_family(name):
    """Imported plan names use a family title followed by ' - '."""
    return str(name).split(' - ',1)[0].split(' — ',1)[0].strip()


def plan_label(name):
    family=product_family(name)
    return str(name)[len(family):].lstrip(' -—').strip() or family


def plan_tier(name):
    import re
    label=plan_label(name)
    normalized=label.casefold().replace('\u200c',' ')
    for key,words in (
        ('Go',('go','گو')),('Plus',('plus','پلاس')),('Pro',('pro','پرو')),
        ('Business',('business','بیزنس')),('Codex',('codex','کدکس')),
        ('Ultra',('ultra','اولترا')),('Starter',('starter','استارتر')),
        ('Creator',('creator','کریتور')),('Premium',('premium','پریمیوم')),
    ):
        if any(re.match(r'^'+re.escape(word)+r'(?=\W|$)',normalized) for word in words):return key
    return 'سایر پلن‌ها'


def tier_plan_label(name):
    import re
    label=plan_label(name)
    return re.sub(r'^(?:Go|Plus|Pro|Business|Codex|Ultra|Starter|Creator|Premium|گو|پلاس|پرو|بیزنس|کدکس|اولترا|استارتر|کریتور|پریمیوم)\s*',
                  '',label,flags=re.I).strip() or label
