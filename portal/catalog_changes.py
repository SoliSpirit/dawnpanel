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
        if not full:a=old
        notice='' if not fresh or fresh['kind']=='discovered' else ('quote' if fresh['kind'] in ('price','basis') else 'change')
        delta={'fields':history['fields'] if history else {}}
        if not history:delta['full_unchanged']=True
        # Two removals describe the same presence transition even if the
        # intermediate observation had a different last-known price or name.
        if fresh and (fresh!=history or fresh['kind']=='removed' and old!=a):
            delta['latest']={**fresh,'before_quote':old[1:4] if old else None}
            if fresh['kind']=='removed' and old and a:
                if old[0] and old[0]!=a[0]:delta['latest']['label']=old[0]
                if old[4]!=a[4]:delta['latest']['page']=old[4] or ''
        found.append((key,a,b,b or a or old,(history or fresh)['kind'],delta,notice))
    return found


def record_changes(source,current,batch,changes,*,full,first):
    linked={i.link.external_id:i for i in batch.items.filter(source=source).select_related('link')}
    events=[]
    for key,a,b,info,kind,delta,notice in changes:
        item=linked.get(key)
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


def observed_fields(event,alert=False):
    delta=event.delta or {}
    return (delta.get('latest',delta) if alert else delta).get('fields',{})


def previous_quote(event,*,alert):
    latest=(event.delta or {}).get('latest') if alert else None
    if latest:
        if 'before_quote' in latest:return latest['before_quote'] or (None,None,None)
        # Older snapshots didn't store the intermediate quote on removals.
        # Don't substitute a price from a different point in time.
        if latest['kind'] in LIFECYCLE:return None,None,None
        fields=latest['fields']
        return tuple(fields[k][0] if k in fields else v for k,v in (
            ('price',event.after),('basis',event.new_units),('available',event.available)))
    return event.before,event.old_units,event.was_available


def field_rows(event,*,alert=False):
    return [(LABELS[k],format_value(k,a),format_value(k,b)) for k,(a,b) in observed_fields(event,alert).items() if k in LABELS]


PRICE_FIELDS=('price','regular_price','sale_price')


def grouped_fields(fields):
    """Keep all labels. Only coalesce money fields with the exact same old AND new amounts."""
    groups={}
    for k in PRICE_FIELDS:
        if k in fields:
            # WooCommerce sends numeric strings for the ancillary price fields.
            pair=tuple(None if v is None else str(v) for v in fields[k])
            groups.setdefault(pair,[]).append(k)
    labels={k:LABELS[k] for k in fields if k in LABELS}
    for keys in groups.values():
        if len(keys)>1:
            labels[keys[0]]=' / '.join(LABELS[k] for k in keys)
            for k in keys[1:]:del labels[k]
    return [(labels[k],k,fields[k]) for k in LABELS if k in labels]


def display_fields(event,*,alert=False):
    return [(label,format_value(k,a),format_value(k,b)) for label,k,(a,b) in grouped_fields(observed_fields(event,alert))]


def excerpt_pair(old,new,limit):
    """When long descriptions differ near the end, show the change rather than two identical prefixes."""
    common=0
    for a,b in zip(old,new):
        if a!=b:break
        common+=1
    start=max(0,common-limit//3) if max(len(old),len(new))>limit and common>=limit-1 else 0
    def clip(v):
        part=v[start:];n=limit-int(bool(start))
        return ('…' if start else '')+(part if len(part)<=n else part[:n-1]+'…')
    return clip(old),clip(new)


def changed_title(event,*,alert=False):
    delta=event.delta or {}
    if not alert and delta.get('full_unchanged'):return 'بازگشت به وضعیت فهرست کامل قبلی'
    d=delta.get('latest',delta) if alert else delta
    kind=d.get('kind',event.kind)
    if kind in LIFECYCLE or not d.get('fields'):return KIND_LABELS[kind]
    return '، '.join(label for label,_,_ in grouped_fields(d['fields']))


def change_summary(batch,*,alerts=False):
    qs=batch.changes.exclude(notice='') if alerts else batch.changes
    counts=Counter();kinds=set();total=proposals=0
    for kind,delta,notice,status in qs.order_by().values_list('kind','delta','notice','item__status'):
        total+=1
        proposals+=int(notice=='quote' and status=='pending')
        delta=delta or {}
        if not alerts and delta.get('full_unchanged'):
            counts['بازگشت به وضعیت فهرست کامل قبلی']+=1;kinds.add('restored');continue
        if alerts:delta=delta.get('latest',delta)
        kind=delta.get('kind',kind)
        if kind in LIFECYCLE or not delta:
            counts[KIND_LABELS[kind]]+=1;kinds.add(kind)
        else:
            fields=delta['fields']
            counts.update(label for label,_,_ in grouped_fields(fields))
            kinds.update('price' if k in PRICE_FIELDS else k for k in fields)
    title={'eta':'تغییر زمان تقریبی تکمیل','price':'تغییر قیمت منبع','added':'محصولات تازهٔ منبع',
           'removed':'حذف از فهرست منبع','available':'تغییر موجودی منبع','basis':'تغییر مبنای قیمت'}.get(next(iter(kinds))) if len(kinds)==1 else None
    summary=' · '.join(f'{label}: {fa_number(n)}' for label,n in counts.items())
    return {'title':title or 'تغییرات محصولات منبع','proposals':proposals,'total':total,
            'text':(f'تغییر در {fa_number(total)} محصول منبع · '+summary if total else 'تغییری در فهرست منبع ثبت نشد.')}


def overview(batch,*,alerts=False):
    return change_summary(batch,alerts=alerts)['text']
