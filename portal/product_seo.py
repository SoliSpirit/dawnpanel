"""The selected SKU owns its page; the family is navigation, not a single offer."""
from django.utils.text import Truncator

from .models import Post
from .customer_copy import customer_text
from .store_catalog import MESSAGING
from .storefront_copy import destination_guide,plan_details
from .templatetags.ui import fa_number


def plan_text(text,product):
    return customer_text(text.replace('{min}',fa_number(product.min_order)).replace('{pack}',fa_number(product.price_per)))


def plan_page(product,family):
    copy=getattr(product,'page_copy',None)
    heading=plan_text(copy.heading,product) if copy and copy.heading else customer_text(product.name)
    digital=product.platform=='ai' or (family.imported and family.section not in MESSAGING)
    intro=plan_text(copy.intro,product) if copy and copy.intro else ''
    if not intro:
        # A newly published plan also has a useful default. Do not copy a
        # sibling's activation method, duration, delivery promises or price.
        if digital:
            subject=product.name
            if product.visual and product.visual.plan_name and product.visual.plan_name not in subject:
                subject+='، '+product.visual.plan_name
            intro=subject+'؛ '+(family.summary or 'شرایط تحویل و مشخصات این انتخاب را پیش از خرید بررسی کنید.')
        else:
            guide=destination_guide(product) if product.need_link else None
            intro=f'{heading}؛ حداقل سفارش {fa_number(product.min_order)} عدد است.'
            if guide:intro+=' '+guide[1]
    intro=customer_text(' '.join(intro.split()))
    title=heading if heading.startswith('خرید ') or (copy and copy.heading) else 'خرید '+heading
    return {'heading':heading,'title':title+' | دان‌پنل','intro':intro,
            'description':customer_text(product.seo_description) or Truncator(intro).chars(160),
            'digital':digital,'note':plan_text(copy.buying_note,product) if copy else '','details':plan_details(product,family),
            'guide':Post.objects.filter(pk=copy.guide_id,published=True).only('title','slug').first()
                    if copy and copy.guide_id else None}
