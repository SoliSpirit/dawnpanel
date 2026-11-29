"""Read supplier evidence by stable offer ID. No checkout or sourcing decisions."""
from datetime import timedelta
from math import lcm

from django.db.models import OuterRef,Q,Subquery
from django.utils import timezone

from .models import SourceProduct,SourceSyncSettings,SupplierCatalogSnapshot,SupplierPlanPair
from .source_links import product_page
from .templatetags.ui import fa_datetime,fa_number


SOURCES=dict(SourceSyncSettings._meta.get_field('source').choices)
OTHER={'denapanel':'premstore','premstore':'denapanel'}


def key_filter(keys,source_field='source',id_field='external_id'):
    query=Q(pk__in=[])
    for source in SOURCES:
        ids={k for s,k in keys if s==source}
        if ids:query|=Q(**{source_field:source,id_field+'__in':ids})
    return query


class QuoteBook:
    """One set of complete-feed rows/timestamps per page, not one read per SKU."""
    def __init__(self):
        settings=SourceSyncSettings.objects.filter(source=OuterRef('source'))
        self.feeds={s.source:s for s in SupplierCatalogSnapshot.objects.annotate(
            checked=Subquery(settings.values('last_success')[:1]),attempt=Subquery(settings.values('last_attempt')[:1]),
            failed=Subquery(settings.values('last_error')[:1]))}
        self.links={}
        self.now=timezone.now()

    def load(self,keys):
        for link in SourceProduct.objects.filter(key_filter(set(keys))):
            self.links[link.source,link.external_id]=link

    def offer(self,key,pair=None):
        source,k=key
        feed=self.feeds.get(source)
        link=self.links.get(key)
        at=feed.checked if feed else None
        row=feed.entries.get(k) if feed else None
        failed=bool(feed and feed.failed)
        origin='فهرست کامل'
        legacy=False
        if link and (not feed or link.observed_at and (not at or link.observed_at>at)):
            at=link.observed_at
            failed=bool(failed and (not at or not feed.attempt or feed.attempt>=at))
            if link.target_quote is not None:
                row=link.target_quote;origin='بررسی همین شناسه'
            else:
                # Imports / pre-upgrade targeted checks don't prove the current
                # supplier plan title. Show their amount but never rank on it.
                legacy=True;origin='آخرین ثبت ردیف'
                row=(None if link.review_status=='missing' else [
                    (row or [''])[0] or link.family_name,link.last_price,link.feed_units,link.available,link.evidence_url])
        name=(row[0] if row else '') or (getattr(pair,source+'_name') if pair else '')
        price,declared,available=(row[1:4] if row else (None,None,None))
        url=product_page(source,row[4],k) if row else ''
        minimum,maximum=row[5:7] if row and len(row)>6 else (None,None)
        override=link.pack_override if link else None
        basis=pair.bases.get(source) if pair else None
        unit_source=''
        units=declared
        single=bool(declared and declared>1 and (maximum==1 or maximum is None and basis and basis.get('one_only')))
        if basis and basis['declared']!=declared:
            units=None;unit_source='مبنای اعلام‌شده تغییر کرده است.'
        elif basis and basis['units']:
            units=basis['units'];unit_source='تأیید مدیر برای مقایسه'
        elif override:
            units=override;unit_source='مبنای ثبت‌شده برای منبع محصول'
        elif single or basis:
            units=None;unit_source='مبنای اعلام‌شده نیاز به بررسی دارد.'
        stale=not at or at<self.now-timedelta(hours=24) or at>self.now
        return {'source':source,'supplier':SOURCES[source],'id':k,'name':name,'price':price,'feed_units':declared,
                'units':units,'available':available,'url':url or (link.evidence_url if link else ''),
                'origin':origin,'at':at.isoformat() if at else None,'when':fa_datetime(at) if at else None,
                'stale':stale,'failed':failed,'legacy':legacy,'present':bool(row),'unit_source':unit_source,
                'pack_override':override,'maximum':maximum,'minimum':minimum,'single':single,
                'basis_input':basis['units'] if basis and basis['declared']==declared else None,
                'stock':('موجود' if available else 'ناموجود') if row else (
                    'شناسه در فهرست نیست' if feed or at else 'قیمت دریافت نشده')}

    def comparison(self,pair,primary='denapanel'):
        a,b=(self.offer(pair.key(s),pair) for s in (primary,OTHER[primary]))
        data={'offers':[a,b],'delta':None,'common':None,'cheaper':'','conditional':''}
        if not all(o['present'] and o['price'] and o['feed_units'] for o in (a,b)):
            status='missing';summary='برای یکی از منابع قیمت در دسترس نیست.'
        elif any(o['legacy'] or o['name']!=getattr(pair,o['source']+'_name') for o in (a,b)):
            status='identity';summary='عنوان یا مشخصات پلن نیاز به تأیید دوباره دارد.'
        elif any(o['stale'] or o['failed'] for o in (a,b)):
            status='stale';summary='برای مقایسهٔ قطعی، بررسی موفق و تازهٔ هر دو منبع لازم است.'
        elif not all(o['available'] for o in (a,b)):
            status='unavailable';summary='هر دو پلن هم‌زمان موجود نیستند.'
        elif not all(o['units'] for o in (a,b)):
            status='basis';summary='برای مقایسهٔ قطعی، تعداد مبنای قیمت را مشخص کنید.'
            # Dena's single-subscription rows say 1/1 but its public column says
            # "per 1,000". Expose the one-unit scenario only as a conditional.
            x,y=(a,b) if a['units'] is None else (b,a)
            if x['single'] and y['units']==1:
                d=x['price']-y['price']
                difference=(f'{fa_number(abs(d))} تومان {"کمتر" if d<0 else "بیشتر"} از {y["supplier"]}' if d else 'برابر با منبع دیگر')
                data['conditional']=f'اگر مبلغ {x["supplier"]} برای یک عدد باشد، قیمت آن برای یک عدد {difference} است.'
        else:
            status='compared';q=lcm(a['units'],b['units'])
            for o in (a,b):o['normalized']=o['price']*(q//o['units'])
            d=a['normalized']-b['normalized']
            cheaper=(a if d<0 else b)['supplier'] if d else ''
            data.update(common=q,delta=abs(d),cheaper=cheaper,limit_note=any(
                o['maximum'] and q>o['maximum'] or o['minimum'] and q<o['minimum'] for o in (a,b)))
            summary=(f'برای {fa_number(q)} عدد، {cheaper} {fa_number(abs(d))} تومان ارزان‌تر است.' if d else
                     f'قیمت دو منبع برای {fa_number(q)} عدد برابر است.')
        return {**data,'status':status,'summary':summary}


def pair_for(key):
    source,k=key
    return SupplierPlanPair.objects.filter(**{source+'_id':k}).first() if source in SOURCES else None


def product_comparison(link):
    key=link.source,link.external_id
    pair=pair_for(key);book=QuoteBook()
    book.links[key]=link
    if pair:
        book.load([pair.key(OTHER[link.source])])
        return book.comparison(pair,link.source)
    return {'offers':[book.offer(key)],'status':'single','summary':'برای این پلن، منبع دوم تأیید نشده است.'}


def freeze_comparisons(batch):
    """Only matched rows are frozen, when the report closes; archives never load today's quotes."""
    pairs=list(SupplierPlanPair.objects.all())
    by_key={p.key(s):p for p in pairs for s in SOURCES}
    if not by_key:return None
    rows=list(batch.items.filter(key_filter(by_key,'link__source','link__external_id')).values_list(
        'link_id','link__source','link__external_id'))
    rows.extend((f'e:{pk}',s,k) for pk,s,k in batch.changes.filter(key_filter(by_key),item__isnull=True).values_list(
        'pk','source','external_id'))
    if not rows:return None
    book=QuoteBook()
    book.load([by_key[s,k].key(side) for _,s,k in rows for side in SOURCES])
    return {str(pk):book.comparison(by_key[s,k],s) for pk,s,k in rows}
