"""The selected SKU owns its page; the family is navigation, not a single offer."""
from django.utils.text import Truncator

from .models import Post
from .store_catalog import MESSAGING
from .storefront_copy import destination_guide,plan_details
from .templatetags.ui import fa_number


def plan_page(product,family):
    copy=getattr(product,'page_copy',None)
    def expand(text):
        return text.replace('{min}',fa_number(product.min_order)).replace('{pack}',fa_number(product.price_per))
    heading=expand(copy.heading) if copy and copy.heading else product.name
    digital=product.platform=='ai' or (family.imported and family.section not in MESSAGING)
    intro=expand(copy.intro) if copy and copy.intro else ''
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
    intro=' '.join(intro.split())
    return {'heading':heading,'title':heading+' | دان‌پنل','intro':intro,
            'description':product.seo_description or Truncator(intro).chars(160),
            'digital':digital,'note':expand(copy.buying_note) if copy else '','details':plan_details(product,family),
            'guide':Post.objects.filter(pk=copy.guide_id,published=True).only('title','slug').first()
                    if copy and copy.guide_id else None}
