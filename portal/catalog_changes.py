"""Full feed vs. last complete feed. Targeted observations never advance this baseline."""
from .models import PriceReviewBatch,SourceChange,SourceProduct,SupplierCatalogSnapshot
from .source_links import product_page
from django.db.models import Count
from .templatetags.ui import fa_number


def overview(batch):
    counts={r['kind']:r['n'] for r in batch.changes.order_by().values('kind').annotate(n=Count('pk'))}
    return ' · '.join(f'{label}: {fa_number(counts[k])}' for k,label in SourceChange.KINDS if k in counts) or 'تغییری در فهرست منبع ثبت نشد.'


def prior_mappings(source):
    return {x.external_id:[x.family_name or f'شناسهٔ {x.external_id}',x.last_price,x.feed_units,x.available,x.evidence_url]
            for x in SourceProduct.objects.filter(source=source).exclude(review_status='missing') if x.last_price and x.feed_units}


def catalog_entry(source,row):
    key=str(row['external_id'])
    name=' '.join(str(row.get('name') or f'شناسهٔ {key}').split())[:500]
    url=product_page(source,row.get('item_url') or row.get('url'),key)
    return [name,row['price'],row['price_per'],row['available'],url,row.get('min_order'),row.get('max_order')]


def catalog_entries(source,rows):
    return {str(row['external_id']):catalog_entry(source,row) for row in rows}


def record_changes(source,current,batch,previous_snapshot,prior):
    first=previous_snapshot is None
    # Unmapped items on the first scan have no known arrival date. Do not call them additions.
    linked={i.link.external_id:i for i in batch.items.filter(source=source).select_related('link')}
    changes=[]
    for key in sorted(current.keys()|prior.keys()):
        a=prior.get(key);b=current.get(key)
        if not a:
            if first and not prior:continue
            kind='discovered' if first else 'added'
        elif not b:kind='removed'
        elif a[1:3]!=b[1:3]:kind='price'
        elif a[3]!=b[3]:kind='availability'
        else:continue
        item=linked.get(key);info=b or a
        changes.append(SourceChange(batch=batch,item=item,source=source,external_id=key,kind=kind,
            label=item.label if item else info[0],before=a[1] if a else None,after=b[1] if b else None,
            old_units=a[2] if a else None,new_units=b[2] if b else None,was_available=a[3] if a else None,
            available=b[3] if b else None,page_url=info[4]))
    SourceChange.objects.bulk_create(changes,batch_size=150)
    SupplierCatalogSnapshot.objects.update_or_create(source=source,defaults={'entries':current})
    locked=PriceReviewBatch.objects.select_for_update().get(pk=batch.pk)
    locked.catalog_sources={**(locked.catalog_sources or {}),source:{'count':len(current),'baseline':first}}
    locked.save(update_fields=['catalog_sources'])
    return len(changes)
