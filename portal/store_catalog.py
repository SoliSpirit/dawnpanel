"""Presentation-only taxonomy. Plans retain their original checkout identities."""
from collections import OrderedDict
from dataclasses import dataclass
from functools import cached_property
import re
import unicodedata

from .models import Order, ProductVisual, SourceProduct
from .catalog_aliases import web_aliases
from django.core.cache import cache
from django.db.models import BooleanField, Case, Count, Value, When
from django.urls import reverse
from .publication import published_products
from .services import BusinessError, price_for, web_stock_hold
from .storefront_copy import product_copy
from .customer_copy import customer_text
from .messenger_kinds import KINDS,KIND_ORDER,order_kind


TAXONOMY = [
    ('ai', 'هوش مصنوعی', '✦', 'نوشتن، ساختن و ایده‌پردازی'),
    ('business', 'بهره‌وری و کسب‌وکار', '▤', 'ابزارهای کار و مدیریت'),
    ('development', 'برنامه‌نویسی و توسعه', '⌘', 'همراه توسعه‌دهنده‌ها'),
    ('music', 'موسیقی و صدا', '♫', 'شنیدن، تمرکز و کشف'),
    ('design', 'طراحی و تدوین', '◈', 'از ایده تا تصویر'),
    ('education', 'آموزش و مهارت', '↗', 'هر روز یک قدم جلوتر'),
    ('software', 'نرم‌افزار و سیستم‌عامل', '⊞', 'ابزارهای کاربردی دیجیتال'),
    ('video', 'فیلم و ویدیو', '▷', 'دنیای تماشا و سرگرمی'),
    ('social', 'اشتراک شبکه‌های اجتماعی', '◎', 'امکانات بیشتر، تجربه بهتر'),
    ('telegram', 'خدمات تلگرام', '➤', 'ممبر، بازدید و خدمات کانال'),
    ('rubika', 'خدمات روبیکا', '◉', 'خدمات کانال و محتوا'),
    ('eitaa', 'خدمات ایتا', '◌', 'خدمات کانال و محتوا'),
    ('bale', 'خدمات بله', '◍', 'خدمات کانال و محتوا'),
    ('subscriptions', 'سایر اشتراک‌ها', '＋', 'انتخاب‌های بیشتر'),
]
CATEGORY_MAP = {
    'هوش مصنوعی':'ai', 'بهره‌وری و کسب‌وکار':'business',
    'برنامه‌نویسی و توسعه':'development', 'موزیک':'music',
    'طراحی و تدوین':'design', 'آموزش و مهارت':'education',
    'سیستم‌عامل و نرم‌افزار':'software', 'فیلم و ویدیو':'video',
    'شبکه‌های اجتماعی':'social',
}
MESSAGING = {'telegram','rubika','eitaa','bale'}
SEARCH_CHARS = str.maketrans('يك۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', 'یک01234567890123456789')
# Search reaction choices as symbols too. Text/emoji presentation is immaterial;
# joined reactions (❤‍🔥), skin tones and flags identify distinct choices.
_PICTOGRAPH = r'[\u2190-\u27bf\U0001f000-\U0001faff][\U0001f3fb-\U0001f3ff]?'
_EMOJI = re.compile(r'[\U0001f1e6-\U0001f1ff]{2}|[0-9#*]\u20e3|'+_PICTOGRAPH+r'(?:\u200d'+_PICTOGRAPH+r')*')


def search_symbols(value):
    return set(_EMOJI.findall(value.replace('\ufe0f','').replace('\ufe0e','')))


BRANDS = (
    ('chatgpt', ('chatgpt', 'chat gpt', 'چت جی پی تی', 'چت جیپیتی')),
    ('gemini', ('gemini', 'جمینای')),
    ('claude', ('claude', 'کلاد', 'کلود')),
)


def search_text(value):
    text = unicodedata.normalize('NFKC', value).casefold().translate(SEARCH_CHARS)
    text = ''.join(char for char in text if not unicodedata.combining(char) and char != 'ـ')
    return ' '.join(re.findall(r'[^\W_]+', text))


def section_for(product, link=None):
    if link and link.source == 'premstore':
        return CATEGORY_MAP.get(product.category.name, 'ai' if product.platform == 'ai' else 'subscriptions')
    return product.platform if product.platform in {'ai','telegram','rubika','eitaa','bale'} else 'subscriptions'


def payable(product):
    try:
        return price_for(product, product.min_order)[0]
    except BusinessError:
        return None


@dataclass
class Family:
    name: str
    summary: str
    section: str
    plans: list
    imported: bool
    completed_orders: int = 0

    @property
    def first(self):
        return self.plans[0]

    @property
    def url(self):
        return self.first.get_absolute_url()

    @cached_property
    def plans_url(self):
        # first is the cheapest orderable SKU and can change on any price or
        # stock update. Keep the comparison page address independent of that.
        return reverse('family_plans',args=[min(p.pk for p in self.plans)])

    @property
    def card_url(self):
        if len(self.plans)>1:return self.plans_url
        return self.url+('#purchase' if self.minimum is not None else '')

    @property
    def minimum(self):
        prices = [p.catalog_price for p in self.plans if p.catalog_price is not None]
        return min(prices) if prices else None

    @property
    def sold_out(self):
        return all(p.sold_out for p in self.plans)

    @property
    def search_plans(self):
        return [p for plan in self.plans for p in (plan, *plan.web_aliases)]

    @property
    def label(self):
        return next(row[1] for row in TAXONOMY if row[0] == self.section)

    @property
    def subscription(self):
        return self.imported or self.section not in MESSAGING

    @cached_property
    def service_kind(self):
        return '' if self.subscription else order_kind(self.section,search_text(self.first.name))

    @property
    def service_label(self):
        return KINDS.get(self.service_kind,'')


def known_ai_brand(name):
    text = ' '+search_text(name)+' '
    matches = [brand for brand,aliases in BRANDS if any(' '+alias+' ' in text for alias in aliases)]
    return matches[0] if len(matches) == 1 else None


def families():
    products = list(published_products().select_related('category','tax_policy','sale_override','inventory').annotate(
        sold_out=Case(When(web_stock_hold(),then=Value(True)),default=Value(False),output_field=BooleanField())).order_by('id'))
    visuals = {v.product_id:v for v in ProductVisual.objects.filter(product_id__in=[p.pk for p in products])}
    links = {s.product_id:s for s in SourceProduct.objects.filter(product_id__in=[p.pk for p in products])}
    aliases = web_aliases(products, links)
    for p in products:
        p._visual_cache = visuals.get(p.pk)
        p.web_aliases = []
    for p in products:
        if p.pk in aliases:
            aliases[p.pk].web_aliases.append(p)
    groups = OrderedDict()
    for p in products:
        if p.pk in aliases:
            continue
        p.catalog_price = None if p.sold_out else payable(p)
        link = links.get(p.pk)
        imported = bool(link and link.source == 'premstore')
        # No guessing from names: only the supplier's shared parent URL groups plans.
        key = ('premstore',link.source_url) if imported and link.source_url else ('product',p.pk)
        if key not in groups:
            label = p.visual.plan_name if p.visual else ''
            name = link.family_name if imported else ''
            if not name:
                suffix = ' - ' + label
                name = p.name[:-len(suffix)] if label and p.name.endswith(suffix) else p.name
            groups[key] = Family(customer_text(name), customer_text(link.family_summary) if imported else '',
                                 section_for(p,link), [], imported)
        groups[key].plans.append(p)
    # Original merchant plans remain purchasable. Only recognized AI brands with
    # exactly one imported parent share a display card; no source link is created.
    imported_brands = {}
    for family in groups.values():
        brand = known_ai_brand(family.name)
        if family.imported and brand:
            imported_brands.setdefault(brand, []).append(family)
    for key,family in list(groups.items()):
        if family.imported or family.section != 'ai' or family.first.pk in links:
            continue
        matches = imported_brands.get(known_ai_brand(family.name), [])
        if len(matches) == 1:
            matches[0].plans.extend(family.plans)
            del groups[key]
    for family in groups.values():
        family.plans.sort(key=lambda p:(p.sold_out,p.catalog_price is None,p.catalog_price or 0,p.pk))
    order = {row[0]:index for index,row in enumerate(TAXONOMY)}
    return sorted(groups.values(), key=lambda f:(order[f.section],not f.imported,KIND_ORDER.get(f.service_kind,0),f.first.pk))


def category_tiles(items):
    return [dict(key=key,name=name,symbol=symbol,description=description,
                 count=sum(f.section == key for f in items))
            for key,name,symbol,description in TAXONOMY
             if any(f.section == key for f in items)]


def _completed_order_counts():
    # One fulfilled purchase is one vote, regardless of pack size or price.
    # Both channels share this order book, including orders before OrderEvent.
    return dict(Order.objects.filter(status='completed',product_id__isnull=False,quantity__gt=0,total_price__gt=0)
                .order_by().values('product_id').annotate(n=Count('pk')).values_list('product_id','n'))


def by_purchases(items):
    if not items:return []
    # Only anonymous SKU totals are cached; availability and family membership
    # still come from the current public catalogue on every request.
    counts=cache.get_or_set('store:completed-orders-by-sku:v1',_completed_order_counts,60)
    for f in items:
        f.completed_orders=sum(counts.get(p.pk,0) for p in f.search_plans)
    # Stable ties preserve the catalogue (or related-service) order.
    return sorted(items,key=lambda f:(f.minimum is None,-f.completed_orders))


def home_features(items):
    available=by_purchases([f for f in items if f.minimum is not None])
    best=[f for f in available if f.completed_orders][:4]
    if best:return best,True
    # A varied shelf of suggestions until there are actual purchases.
    sections={f.section:f for f in available}
    keys=dict.fromkeys(('ai','music','design','business','development','education',*sections))
    return [sections[key] for key in keys if key in sections][:4],False


def related_families(items,current):
    candidates=[f for f in items if f.section==current.section and f is not current]
    if current.service_kind:candidates.sort(key=lambda f:f.service_kind!=current.service_kind)
    return by_purchases(candidates)[:4]


def filter_families(items, *, section='', platform='', category='', query='', collection=''):
    result = []
    symbols=search_symbols(query)
    requested=bool(query.strip())
    query = search_text(query)
    if requested and not (query or symbols):
        return []
    terms = next((aliases for _,aliases in BRANDS if query in aliases), ())
    for family in items:
        if section and family.section != section:
            continue
        if collection and (family.section in MESSAGING) != (collection == 'messaging'):
            continue
        matches = [p for p in family.search_plans if (not platform or p.platform == platform)
                   and (not category or str(p.category_id) == category)]
        if not matches:
            continue
        if query or symbols:
            copy=' '.join([family.name,family.summary,family.service_label]+[p.name+' '+product_copy(p) for p in matches])
            if symbols and not symbols.issubset(search_symbols(copy)):
                continue
            text = search_text(copy)
            if terms and not any(term in text for term in terms):
                continue
            if not terms and not all(word in text for word in query.split()):
                continue
        result.append(family)
    return result
