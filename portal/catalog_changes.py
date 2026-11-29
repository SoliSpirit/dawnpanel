"""Frozen field-level changes. A targeted observation never advances a full-feed baseline."""
from collections import Counter
import unicodedata

from .models import PriceReviewBatch,SourceChange,SourceProduct,SupplierCatalogSnapshot
from .source_links import product_page
from .templatetags.ui import fa_number


# Keep the first seven slots readable by older price comparisons. Additional
# public offer attributes are keyed: absence in an old schema means unknown.
CORE=('name','price','basis','available','page','minimum','maximum')
LABELS={
    'presence':'حضور در فهرست','name':'نام محصول','price':'قیمت منبع','basis':'قیمت به‌ازای',
    'available':'موجودی','page':'لینک پلن','minimum':'حداقل سفارش','maximum':'حداکثر سفارش',
    'plan_name':'نام پلن','family_name':'نام خانواده','category':'دسته‌بندی','description':'توضیحات',
    'family_summary':'معرفی خانواده','parent_page':'صفحهٔ خانواده','sku':'کد کالا',
    'regular_price':'قیمت عادی','sale_price':'قیمت حراج','on_sale':'حراج فعال','purchasable':'قابل خرید',
    'backorder':'پیش‌سفارش','remaining':'تعداد باقی‌ماندهٔ اعلام‌شده','single':'فروش تکی',
    'limits':'محدودهٔ خرید در منبع','multiple':'گام تعداد سفارش','eta':'زمان اعلام‌شدهٔ تکمیل',
    'images':'تصاویر','tags':'برچسب‌ها','brands':'برندها','categories':'دسته‌های منبع',
    'attributes':'ویژگی‌های این پلن','platform':'نوع خدمت','category_id':'شناسهٔ دسته',
    'product_description':'توضیحات کامل محصول','parent_id':'شناسهٔ محصول مادر',
    'product_type':'نوع عرضه','rating':'امتیاز منبع','reviews':'تعداد نظرها',
}
KIND_LABELS=dict(SourceChange.KINDS)
LIFECYCLE={'added','removed','discovered'}


def clean_text(value):
    return ' '.join(unicodedata.normalize('NFC',str(value or '')).split())


def catalog_entry(source,row):
    key=str(row['external_id'])
    name=clean_text(row.get('name') or f'شناسهٔ {key}')[:500]
    url=product_page(source,row.get('item_url') or row.get('url'),key)
    extra={k:clean_text(row.get(k)) for k in
           ('plan_name','family_name','category','description','family_summary','platform')}
    extra.update(row.get('public_details',{}))
    if source=='premstore':extra['parent_page']=product_page(source,row.get('url'),key)
    return [name,row['price'],row['price_per'],row['available'],url,row.get('min_order'),row.get('max_order'),extra]


def catalog_entries(source,rows):
    return {str(row['external_id']):catalog_entry(source,row) for row in rows}


def mapped_entry(link):
    # A merchant title/family or a fallback ID is not an observed supplier title.
    return None if link.review_status=='missing' else [None,link.last_price,link.feed_units,link.available,link.evidence_url or None]


def prior_mappings(source):
    return {x.external_id:mapped_entry(x) for x in SourceProduct.objects.filter(source=source)
            if x.last_price and x.feed_units and x.review_status!='missing'}


def values(entry):
    return dict(zip(CORE,entry)) | (entry[7] if len(entry)>7 else {})


def difference(a,b,*,first=False):
    if not a and not b:return None
    if not a:return {'kind':'discovered' if first else 'added','fields':{'presence':[None if first else False,True]}}
    if not b:return {'kind':'removed','fields':{'presence':[True,False]}}
    old,new=values(a),values(b)
    fields={k:[old[k],new[k]] for k in LABELS if k in old and k in new and old[k]!=new[k]
            and not (k in ('name','page') and old[k] is None)}
    if not fields:return None
    kind=next((kind for k,kind in [('price','price'),('basis','basis'),('available','availability')] if k in fields),'edited')
    return {'kind':kind,'fields':fields}


def plan_changes(keys,current,prior,recent,*,first,full):
    """Compare full snapshots for history; notify against the latest successful
    observation of the same ID (including an intervening targeted check)."""
    found=[]
    for key in sorted(keys):
        a,b=prior.get(key),current.get(key)
        old=recent.get(key,a)
        fresh=difference(old,b,first=first and key not in recent)
        history=difference(a,b,first=first) if full else fresh
        if not history and not fresh:continue
        if first and not prior and key not in recent and not a:continue
        if not history:a=old;history=fresh
        if not full:a=old
        notice='' if not fresh or fresh['kind']=='discovered' else ('quote' if fresh['kind'] in ('price','basis') else 'change')
        delta={'fields':history['fields']}
        if notice and fresh!=history:delta['latest']=fresh
        found.append((key,a,b,history['kind'],delta,notice))
    return found


def record_changes(source,current,batch,changes,*,full,first):
    linked={i.link.external_id:i for i in batch.items.filter(source=source).select_related('link')}
    events=[]
    for key,a,b,kind,delta,notice in changes:
        info=b or a;item=linked.get(key)
        events.append(SourceChange(batch=batch,item=item,source=source,external_id=key,kind=kind,delta=delta,notice=notice,
            label=info[0] or (item.label if item else f'شناسهٔ {key}'),before=a[1] if a else None,after=b[1] if b else None,
            old_units=a[2] if a else None,new_units=b[2] if b else None,was_available=a[3] if a else None,
            available=b[3] if b else None,page_url=info[4] or ''))
    SourceChange.objects.bulk_create(events,batch_size=100)
    if full:
        SupplierCatalogSnapshot.objects.update_or_create(source=source,defaults={'entries':current})
        locked=PriceReviewBatch.objects.select_for_update().get(pk=batch.pk)
        locked.catalog_sources={**(locked.catalog_sources or {}),source:{'count':len(current),'baseline':first}}
        locked.save(update_fields=['catalog_sources'])


def format_value(k,v):
    if k=='presence':return {True:'در فهرست',False:'خارج از فهرست',None:'پیشینه نامشخص'}[v]
    if v is None or v=='':return 'اعلام نشده'
    if k=='available':return 'موجود' if v else 'ناموجود'
    if type(v) is bool:return 'بله' if v else 'خیر'
    if k in ('price','regular_price','sale_price'):return fa_number(v)+' تومان'
    if k=='basis':return 'هر '+fa_number(v)+' عدد'
    if k=='platform':return {'ai':'اشتراک هوش مصنوعی','other':'سایر','telegram':'تلگرام'}.get(v,v)
    if type(v) is int:return fa_number(v)
    return str(v)


def field_rows(event,*,alert=False):
    delta=event.delta or {}
    fields=(delta.get('latest',delta) if alert else delta).get('fields',{})
    return [(LABELS[k],format_value(k,v[0]),format_value(k,v[1])) for k,v in fields.items() if k in LABELS]


def changed_title(event,*,alert=False):
    delta=event.delta or {}
    d=delta.get('latest',delta) if alert else delta
    kind=d.get('kind',event.kind)
    if kind in LIFECYCLE or not d.get('fields'):return KIND_LABELS[kind]
    return '، '.join(LABELS[k] for k in LABELS if k in d['fields'])


def overview(batch,*,alerts=False):
    qs=batch.changes.exclude(notice='') if alerts else batch.changes
    counts=Counter()
    for kind,delta in qs.order_by().values_list('kind','delta'):
        delta=delta or {}
        if alerts:delta=delta.get('latest',delta)
        kind=delta.get('kind',kind)
        if kind in LIFECYCLE or not delta:counts[KIND_LABELS[kind]]+=1
        else:counts.update(LABELS[k] for k in delta['fields'] if k in LABELS)
    return ' · '.join(f'{label}: {fa_number(n)}' for label,n in counts.items()) or 'تغییری در فهرست منبع ثبت نشد.'
