"""Create exactly one hidden SKU from a reviewed, still-current supplier offer."""
import hashlib
import json
from datetime import timedelta

from django import forms
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError,transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone

from .catalog_changes import clean_text
from .models import Audit,Category,Product,ProductSaleOverride,ProductVisual,SourceChange,SourceProduct,SourceSyncSettings,SupplierCatalogSnapshot
from .pricing import BusinessError,MAX_QUANTITY,MAX_TOTAL
from .source_links import product_page
from .supplier_compare import SOURCES,key_filter


ADDITIONS=('added','discovered')
SALT='portal.single-supplier-draft'


class DraftEdits(forms.Form):
    merchant_name=forms.CharField(label='نام محصول',max_length=500)
    merchant_description=forms.CharField(label='توضیحات فروشگاه',required=False)
    sale_price=forms.CharField(label='قیمت فروش ثابت',required=False,max_length=24)
    min_order=forms.CharField(label='حداقل تعداد سفارش',required=False,max_length=12)
    max_order=forms.CharField(label='حداکثر تعداد سفارش',required=False,max_length=12)

    def clean_sale_price(self):
        from .review_queue import toman_input
        value=self.cleaned_data['sale_price']
        return toman_input(value) if value else None

    def clean_min_order(self):
        return self._quantity('min_order')

    def clean_max_order(self):
        return self._quantity('max_order')

    def _quantity(self,field):
        from .review_queue import toman_input
        value=self.cleaned_data[field]
        if not value:return None
        number=toman_input(value)
        if number>MAX_QUANTITY:raise forms.ValidationError('تعداد بیش از محدودهٔ مجاز است.')
        return number


def create_draft(row,category,*,observed_at=None):
    """Shared by the CLI importer and report approvals. Caller owns the transaction."""
    from .destination_copy import destination_prompt
    p=Product.objects.create(
        category=category,name=row['name'][:500],price=row['price'],price_per=row['price_per'],
        min_order=row['min_order'],max_order=row['max_order'],platform=row['platform'],description=row['description'],
        need_link=True,target_type='channel_group' if row['source']=='denapanel' else 'custom',
        target_prompt=destination_prompt(row['name'],row['platform']) or 'اطلاعات لازم برای تحویل را مطابق توضیحات محصول وارد کنید؛ رمز و کد ورود ارسال نکنید.',
        is_active=False,show_on_website=False,show_on_telegram=False)
    link=SourceProduct.objects.create(source=row['source'],external_id=row['external_id'],product_id=p.pk,
        source_url=row['url'] if len(row['url'])<=1000 else '',item_url=row['item_url'],last_price=row['price'],
        available=row['available'],family_name=row.get('family_name','')[:500],family_summary=row.get('family_summary',''),
        observed_at=observed_at,price_baseline={'feed_price_per':str(row['price_per']),'source_price_per':str(row['price_per'])})
    if row.get('plan_name'):ProductVisual.objects.create(product_id=p.pk,image='',plan_name=row['plan_name'][:80])
    return p,link


def draft_spec(event,snapshot,config):
    """Use current complete-feed evidence, not client prices or merchant names."""
    now=timezone.now()
    if (not config or not snapshot or config.last_error or not config.last_success
            or not now-timedelta(hours=24)<=config.last_success<=now):
        raise BusinessError('برای افزودن محصول، ابتدا فهرست این منبع را دوباره دریافت کنید.')
    entry=snapshot.entries.get(event.external_id)
    if not entry:raise BusinessError('این شناسه دیگر در فهرست منبع نیست.')
    if len(entry)<8 or not isinstance(entry[7],dict):
        raise BusinessError('جزئیات این محصول کامل نیست؛ فهرست منبع را دوباره دریافت کنید.')
    name,price,units,available,url,minimum,maximum,meta=entry[:8]
    if available is not True:raise BusinessError('این محصول اکنون در منبع ناموجود است.')
    if (not name or type(price) is not int or not 0<price<=MAX_TOTAL or
            not all(type(v) is int and 0<v<=MAX_QUANTITY for v in (units,minimum,maximum)) or maximum<minimum or
            meta.get('platform') not in (('telegram',) if event.source=='denapanel' else ('ai','other'))
            or not 0<len(meta.get('category',''))<=500):
        raise BusinessError('قیمت، مبنا، محدودهٔ سفارش یا دستهٔ این محصول نیاز به بررسی دارد.')
    page=product_page(event.source,url,event.external_id)
    return {'source':event.source,'external_id':event.external_id,'name':name,'price':price,'price_per':units,
            'available':available,'url':product_page(event.source,meta.get('parent_page'),event.external_id) or page,
            'item_url':page,'min_order':minimum,'max_order':maximum,
            **{k:meta.get(k,'') for k in ('category','platform','description','plan_name','family_name','family_summary')}}


def can_import(request,site):
    pa=site.get_model_admin(Product);sa=site.get_model_admin(SourceProduct)
    return pa.has_add_permission(request) and pa.has_change_permission(request) and sa.has_change_permission(request)


def signature(request,event,row):
    digest=hashlib.sha256(json.dumps(row,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    return [request.user.pk,event.batch_id,event.pk,event.source,event.external_id,digest]


def category_for(request,site,name):
    # Snapshots collapse whitespace; older imports kept the supplier's spacing.
    # Database collations may also ignore emoji. Keep symbols and prefer an
    # exact title; do not guess between candidates or bypass the admin's scope.
    ca=site.get_model_admin(Category)
    categories=Category.objects.only('pk','name').order_by('pk')
    matches=[c for c in categories.filter(name=name) if c.name==name]
    if not matches:
        key=clean_text(name)
        matches=[c for c in categories if clean_text(c.name)==key]
    if len(matches)>1:
        raise BusinessError('چند دسته با نام یکسان پیدا شد؛ پیش از افزودن محصول، دستهٔ درست را مشخص کنید.')
    c=matches[0] if matches else None
    if c:
        if not ca.get_queryset(request).filter(pk=c.pk).exists():raise PermissionDenied
    elif not ca.has_add_permission(request):
        raise BusinessError('دستهٔ این محصول تازه است؛ مجوز افزودن دسته‌بندی لازم است.')
    return c


def prepare_drafts(events,request,site):
    additions=[e for e in events if e.kind in ADDITIONS and e.source in SOURCES]
    if not additions:return
    keys={(e.source,e.external_id) for e in additions}
    sources={s for s,_ in keys}
    mapped={(l.source,l.external_id):l for l in SourceProduct.objects.filter(key_filter(keys))}
    from .admin_supplier_compare import visible
    products=visible(request,site,mapped.values()) if mapped else {}
    can_add=can_import(request,site)
    feeds=SupplierCatalogSnapshot.objects.in_bulk(sources) if can_add else {}
    configs={c.source:c for c in SourceSyncSettings.objects.filter(source__in=sources)} if can_add else {}
    categories={}
    for e in additions:
        key=e.source,e.external_id
        if key in mapped:
            e.linked_product=products.get(key)
            e.draft_note='این شناسه قبلاً به فروشگاه اضافه شده است.'
        elif e.draft_decision=='rejected':e.draft_note='افزودن این محصول در این گزارش رد شد.'
        elif e.draft_decision:e.draft_note='پیش‌نویس این ردیف قبلاً ساخته شده است.'
        elif not can_add:e.draft_note='افزودن این محصول به مجوز افزودن محصول و مدیریت قیمت منبع نیاز دارد.'
        else:
            try:
                row=draft_spec(e,feeds.get(e.source),configs.get(e.source))
                if row['category'] not in categories:categories[row['category']]=category_for(request,site,row['category'])
            except BusinessError as exc:e.draft_note=str(exc)
            except PermissionDenied:e.draft_note='این دسته در محدودهٔ دسترسی شما نیست.'
            else:
                e.draft_row=row;e.new_category=categories[row['category']] is None
                e.draft_stamp=signing.dumps(signature(request,e,row),salt=SALT)


@transaction.atomic
def decide_draft(request,site,batch_pk,event_pk,stamp,action):
    if action not in ('add_draft','edit_draft','reject_draft') or not can_import(request,site):raise PermissionDenied
    e=get_object_or_404(SourceChange.objects.select_for_update(),batch_id=batch_pk,batch__ready=True,pk=event_pk,item__isnull=True,
                        kind__in=ADDITIONS,source__in=SOURCES)
    # Full scans and simultaneous approvals serialize on this supplier. The
    # mapping's unique constraint also protects against a concurrent CLI import.
    cfg=SourceSyncSettings.objects.select_for_update().filter(source=e.source).first()
    if e.draft_decision or SourceProduct.objects.filter(source=e.source,external_id=e.external_id).exists():return False
    if cfg and cfg.running_until and cfg.running_until>timezone.now():
        raise BusinessError('فهرست این منبع در حال به‌روزرسانی است؛ پس از پایان بررسی دوباره تلاش کنید.')
    snap=SupplierCatalogSnapshot.objects.filter(source=e.source).first()
    row=draft_spec(e,snap,cfg)
    try:
        if signing.loads(stamp,salt=SALT,max_age=3600)!=signature(request,e,row):raise signing.BadSignature
    except signing.BadSignature:
        raise BusinessError('مشخصات محصول یا مهلت فرم تغییر کرده است؛ ردیف را دوباره بررسی کنید.') from None
    category=category_for(request,site,row['category'])
    audit={'source':e.source,'external_id':e.external_id,'batch':batch_pk,'event':e.pk}
    if action=='reject_draft':
        e.draft_decision='rejected';e.save(update_fields=['draft_decision'])
        Audit.objects.create(actor=request.user,action='source.draft.reject',object_ref=str(e.pk),details=audit)
        return True
    merchant=None
    if action=='edit_draft':
        form=DraftEdits(request.POST)
        if not form.is_valid():
            field=next(iter(form.errors))
            raise BusinessError(f'{form.fields[field].label}: {form.errors[field][0]}')
        merchant=form.cleaned_data
        minimum=merchant['min_order'] or row['min_order']
        maximum=merchant['max_order'] or row['max_order']
        if minimum>maximum:raise BusinessError('حداقل سفارش نباید بیشتر از حداکثر باشد.')
    try:
        with transaction.atomic():
            category=category or Category.objects.create(name=row['category'])
            p,link=create_draft(row,category,observed_at=cfg.last_success)
            if merchant is not None:
                p.name=merchant['merchant_name'];p.description=merchant['merchant_description']
                p.min_order=merchant['min_order'] or p.min_order
                p.max_order=merchant['max_order'] or p.max_order
                p.save(update_fields=['name','description','min_order','max_order'])
                if merchant['sale_price'] is not None:ProductSaleOverride.objects.create(product=p,units=p.price_per,amount=merchant['sale_price'])
            for obj in (p,link):
                adm=site.get_model_admin(type(obj))
                if not adm.has_change_permission(request,obj) or not adm.get_queryset(request).filter(pk=obj.pk).exists():
                    raise PermissionDenied
            e.draft_decision='added';e.save(update_fields=['draft_decision'])
            Audit.objects.create(actor=request.user,action='source.draft.add',object_ref=str(p.pk),details={
                **audit,'price':p.price,'units':p.price_per,'edited':merchant is not None,'fixed_sale':merchant and merchant['sale_price']})
    except IntegrityError:
        if SourceProduct.objects.filter(source=e.source,external_id=e.external_id).exists():return False
        raise
    return True
