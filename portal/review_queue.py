"""A report is a frozen set of observations. Both review desks use the same writer."""
from datetime import timedelta
from decimal import Decimal,ROUND_CEILING
import csv,io
import re

from django.contrib import messages
from django.core import signing
from django.core.exceptions import PermissionDenied,ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import BigIntegerField,Case,Exists,F,OuterRef,Value,When
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404,redirect,render
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import iri_to_uri
from django.views.decorators.http import require_GET,require_http_methods

from .models import Audit,PriceReviewBatch,PriceReviewItem,Product,ProductSaleOverride,SourceProduct
from .notice_topics import subscribers
from .notice_links import staff_link
from .price_sync import apply_proposal,matches_baseline,price_signature,reject_proposal
from .pricing import BusinessError,MAX_TOTAL
from .product_media import ProfitPercentField
from .templatetags.ui import fa_number

NAMES={'premstore':'پریم‌استور','denapanel':'دناپنل'}
LABEL=dict(SourceProduct._meta.get_field('review_status').choices)|{'stale':'گزارش قدیمی','applied':'تأیید شده'}


def batch_url(pk,*,query=None,fragment=None):
    return staff_link('admin:price_review',[int(pk)],query=query,fragment=fragment)


def source_page(item,link):
    # The report prices are historical; open the current public page for the same mapping.
    if (item.source,item.product_id)!=(link.source,link.product_id):return ''
    return iri_to_uri(link.evidence_url)


def reviewed_sale(i):
    if i.status not in ('pending','unchanged'):return None
    if i.final_sale is not None:return i.final_sale
    if i.fixed_before is not None:return i.fixed_before
    return sale(i.observed,i.final_markup if i.final_markup is not None else i.markup)


def merchant_still_matches():
    """The same frozen price fields that the writer rechecks under lock."""
    p=Product.objects.filter(pk=OuterRef('product_id'),price_currency='TOMAN',price_amount__isnull=True,
        price=OuterRef('base'),price_per=OuterRef('units'),product_profit_percent=OuterRef('markup'))
    fixed=Case(When(sale_override__units=F('price_per'),then=F('sale_override__amount')),default=Value(0),output_field=BigIntegerField())
    return Exists(p.alias(stored_fixed=fixed).filter(stored_fixed=Coalesce(OuterRef('fixed_before'),Value(0),output_field=BigIntegerField())))


def display_row(i):
    newer=PriceReviewItem.objects.filter(link_id=i.link_id,batch__ready=True,batch_id__gt=i.batch_id).exists()
    i.current_observation=(not newer and i.link.observed_at==i.observed_at and i.link.product_id==i.product_id and i.link.source==i.source)
    stale=(not i.decision and i.status in ('pending','unchanged') and
           (not i.current_observation or not i.link.available or i.link.review_status!=i.status or
            not getattr(i,'merchant_matches',True) or (i.link.proposed_price if i.status=='pending' else i.link.last_price)!=i.observed or
            i.observed_at<timezone.now()-timedelta(days=1)))
    i.current_label=LABEL.get(i.decision or ('stale' if stale else i.status),i.status)
    i.source_label=NAMES.get(i.source,i.source)
    i.source_page=source_page(i,i.link)
    # Pre-pack reports recorded only the fresh feed unit. Merchant equality
    # was checked for pending/unchanged status, but no *previous* feed unit
    # was captured. Do not assert that two historical pack prices are equal.
    i.before_units=i.sale_units or (i.units if i.status in ('pending','unchanged') else None)
    i.sale_before=i.fixed_before if i.fixed_before is not None else sale(i.base,i.markup)
    i.percent_sale=sale(i.observed,i.markup)
    i.sale_after=reviewed_sale(i)
    i.editable=not i.decision and not stale and i.status in ('pending','unchanged')
    return i


def live_pending(batch=None):
    rows=batch.items if batch is not None else PriceReviewItem.objects
    return rows.filter(batch__ready=True,status='pending',decision='',link__review_status='pending',link__available=True,
                       source=F('link__source'),product_id=F('link__product_id'),observed=F('link__proposed_price'),
                        observed_at=F('link__observed_at'),observed_at__gte=timezone.now()-timedelta(days=1)).filter(merchant_still_matches()).filter(
                            ~Exists(PriceReviewItem.objects.filter(link_id=OuterRef('link_id'),
                                batch__ready=True,batch_id__gt=OuterRef('batch_id'))))


def digest_rows(batch,rows):
    # Old delivered messages predate field-level deltas; keep their buttons
    # working. New digest counts, previews, pagination AND bulk writes share scope.
    if batch.changes.exclude(notice='').exists():
        return rows.filter(pk__in=batch.changes.filter(notice='quote').values('item_id'))
    return rows


def sale(base,markup):
    if base is None or markup is None:return None
    return int((Decimal(base)*(100+markup)/100).to_integral_value(rounding=ROUND_CEILING))


def current_pack(product):
    if not product or product.price_currency!='TOMAN' or product.price_per<=0:return None
    if product.fixed_sale is not None:return product.fixed_sale
    return sale(product.price if product.price_amount is None else product.price_amount,product.product_profit_percent)


def toman_input(value):
    value=(value or '').strip().translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٬،','01234567890123456789,,'))
    if re.fullmatch(r'(?:[0-9]{1,12}|[0-9]{1,3}(?:,[0-9]{3}){1,3})',value):
        amount=int(value.replace(',',''))
        if 0<amount<=MAX_TOTAL:return amount
    raise ValidationError(f'مبلغ فروش را به تومان، از ۱ تا {fa_number(MAX_TOTAL)} و بدون اعشار وارد کنید.')


def email_sheet(pk,*,notified_only=False):
    from .models import SourceChange
    from .catalog_changes import changed_title,field_rows,previous_quote
    data=io.StringIO();w=csv.writer(data)
    w.writerow(['محصول','منبع','تعداد مبنا','قیمت قبلی منبع','قیمت جدید منبع','فروش هنگام بررسی','فروش پیشنهادی پیش از مالیات','وضعیت','لینک صفحهٔ منبع','مبنای قبلی منبع','مبنای فروش هنگام بررسی','تعداد اعلام‌شدهٔ منبع',
                'تغییر منبع','شناسهٔ منبع','قیمت در فهرست کامل قبلی','قیمت در فهرست کامل تازه','مبنای فهرست قبلی','مبنای فهرست تازه','موجودی قبلی منبع','موجودی تازهٔ منبع',
                'منبع دوم هنگام گزارش','شناسهٔ پلن دوم','قیمت اعلام‌شدهٔ دوم','تعداد اعلام‌شدهٔ دوم','موجودی منبع دوم',
                'زمان مشاهدهٔ منبع دوم','مبنای مقایسه','قیمت اول برای تعداد یکسان','قیمت دوم برای تعداد یکسان','نتیجهٔ مقایسه در گزارش',
                 'جزئیات تغییرات: قبلی ← تازه','پیشنهاد تازه هنگام ثبت اعلان','توضیح مقایسهٔ مشروط','محدودهٔ سفارش برای مقایسه'])
    rows=PriceReviewItem.objects.filter(batch_id=int(pk),batch__ready=True).select_related('link').annotate(merchant_matches=merchant_still_matches())
    qs=SourceChange.objects.filter(batch_id=int(pk),batch__ready=True)
    if notified_only and qs.exclude(notice='').exists():
        qs=qs.exclude(notice='');rows=rows.filter(pk__in=qs.values('item_id'))
    events=list(qs);linked={e.item_id:e for e in events if e.item_id}
    if not rows.exists() and not events:return None
    batch=PriceReviewBatch.objects.only('catalog_sources','supplier_comparisons').get(pk=pk)
    frozen=batch.supplier_comparisons or {}
    def text(v):return "'"+v if v.lstrip().startswith(('=','+','-','@')) else v
    def delta(e,external_id=''):
        if not e:return ['',text(external_id),*(['']*6)]
        availability={True:'موجود',False:'ناموجود',None:''}
        scan=(batch.catalog_sources or {}).get(e.source)
        if scan is None:
            return [changed_title(e,alert=notified_only),text(e.external_id),*(['']*6)]
        had_previous=not scan.get('baseline')
        return [changed_title(e,alert=notified_only),text(e.external_id),e.before if had_previous else None,e.after,
                e.old_units if had_previous else None,e.new_units,availability[e.was_available] if had_previous else '',availability[e.available]]
    def details(e):
        if not e:return ''
        def describe(alert):
            return '؛ '.join(f'{label}: {a} ← {b}' for label,a,b in field_rows(e,alert=alert))
        if not notified_only and (e.delta or {}).get('latest'):
            return 'از آخرین مشاهده: '+describe(True)+'؛ فهرست کامل: '+(describe(False) or 'بدون تغییر')
        return describe(notified_only)
    def comparison(key):
        c=frozen.get(str(key))
        if not c:return ['']*10
        a,b=c['offers']
        return [b['supplier'],text(b['id']),b['price'],b['feed_units'],b['stock'],b['at'],c['common'],
                a.get('normalized'),b.get('normalized'),c['summary']]
    for i in rows.iterator():
        display_row(i);label=' '.join(i.label.split())
        e=linked.get(i.pk);c=frozen.get(str(i.link_id)) or {}
        w.writerow([text(label),i.source_label,i.units,i.previous,i.observed,i.sale_before,i.sale_after,i.current_label,i.source_page,
                     i.previous_units if i.previous is not None else None,i.before_units,i.feed_units or i.units,
                     *delta(e,i.link.external_id),*comparison(i.link_id),details(e),new_quote_label(e,i),*comparison_notes(c)])
    for e in events:
        if not e.item_id:
            key=f'e:{e.pk}'
            before,units,_=previous_quote(e,alert=notified_only)
            w.writerow([text(e.alert_label if notified_only else e.label),NAMES.get(e.source,e.source),e.new_units,before,e.after,None,None,
                        changed_title(e,alert=notified_only),e.alert_page if notified_only else e.page_url,units,None,e.new_units,*delta(e),*comparison(key),details(e),
                        new_quote_label(e,None),*comparison_notes(frozen.get(key) or {})])
    return (f'prices-{int(pk)}.csv','\ufeff'+data.getvalue(),'text/csv')


def new_quote_label(event,item):
    if not event or event.delta is None:return ''
    return 'بله' if event.notice=='quote' and item is not None and item.status=='pending' else 'خیر'


def comparison_notes(c):
    return [c.get('conditional',''),'خارج از محدودهٔ سفارش یکی از منابع؛ فقط مقایسهٔ نرخ' if c.get('limit_note') else '']


def allowed(request,site,write=False):
    source=site.get_model_admin(SourceProduct);product=site.get_model_admin(Product)
    return (source.has_change_permission(request) and product.has_change_permission(request)) if write else (
        source.has_view_or_change_permission(request) and product.has_view_or_change_permission(request))


@transaction.atomic
def decide(batch_pk,*,item_pk=None,markup=None,fixed_sale=None,reject=False,actor=None,telegram_id=None,request=None,site=None):
    if telegram_id is not None:
        if telegram_id not in subscribers('price_review'):raise PermissionDenied
    elif request is None or actor!=request.user or not allowed(request,site,True):raise PermissionDenied
    if item_pk is not None and (type(item_pk) is not int or item_pk<=0):raise PermissionDenied
    if reject and (item_pk is None or markup is not None or fixed_sale is not None):raise PermissionDenied
    if (fixed_sale is not None or markup is not None) and (not item_pk or telegram_id is not None):raise PermissionDenied
    batch=PriceReviewBatch.objects.select_for_update().filter(pk=batch_pk,ready=True).first()
    if batch is None:return 0,0
    rows=batch.items.select_for_update().filter(decision='')
    rows=rows.filter(pk=item_pk,status__in=('pending',) if reject else ('pending','unchanged')) if item_pk else rows.filter(status='pending')
    if telegram_id is not None and item_pk is None:rows=digest_rows(batch,rows)
    items=list(rows.order_by('link_id'))
    links=SourceProduct.objects.select_for_update().order_by('pk').in_bulk([r.link_id for r in items])
    products=Product.objects.select_for_update().order_by('pk').in_bulk(sorted({r.product_id for r in items}))
    if request:
        for model,objects in ((SourceProduct,links),(Product,products)):
            adm=site.get_model_admin(model)
            if len(objects)!=adm.get_queryset(request).filter(pk__in=objects).count() or not all(adm.has_change_permission(request,o) for o in objects.values()):
                raise PermissionDenied
    count=stale=0
    for i in items:
        link=links.get(i.link_id)
        newer=PriceReviewItem.objects.filter(link_id=i.link_id,batch__ready=True,batch_id__gt=i.batch_id).exists()
        valid=(not newer and link and link.available and link.source==i.source and link.product_id==i.product_id
               and (link.proposed_price if i.status=='pending' else link.last_price)==i.observed
               and i.product_id in products and link.observed_at==i.observed_at
               and link.review_status==i.status and i.observed_at>=timezone.now()-timedelta(hours=24))
        if valid and i.status=='unchanged' and fixed_sale is None and (markup is None or markup==i.markup and i.fixed_before is None):continue
        if valid and reject:
            p=products[i.product_id]
            valid=matches_baseline(p,link,price_signature(p))
            if valid:
                reject_proposal(link.pk,actor,expected_observed_at=i.observed_at,telegram_admin_id=telegram_id)
                i.decision='rejected';i.save(update_fields=['decision'])
                count+=1;continue
        elif valid:
            try:valid=apply_proposal(link.pk,actor,expected_observed_at=i.observed_at,markup=markup,fixed_sale=fixed_sale,review=True,telegram_admin_id=telegram_id)
            except BusinessError:valid=False
        i.decision='applied' if valid else 'stale'
        if valid:
            fixed=fixed_sale if fixed_sale is not None else (i.fixed_before if markup is None else None)
            i.final_markup=None if fixed is not None else (markup if markup is not None else i.markup)
            i.final_sale=fixed if fixed is not None else sale(i.observed,i.final_markup)
            count+=1
        else:stale+=1
        i.save(update_fields=['decision','final_markup','final_sale'])
    if count and not reject:Audit.objects.create(actor=actor,action='source.review.decide',object_ref=str(batch.pk),details={'count':count,'telegram_admin_id':telegram_id})
    return count,stale


@require_GET
def reports(request,site,*,archive=False):
    from .report_archive import may_clear
    if not allowed(request,site):raise PermissionDenied
    ready=PriceReviewBatch.objects.filter(ready=True).exclude(kind='refresh').order_by('-pk')
    latest=ready.first()
    older=ready.filter(pk__lt=latest.pk) if latest else ready.none()
    page=Paginator(older,15).get_page(request.GET.get('page')) if archive else None
    return render(request,'admin/portal/price_reports.html',{
        **site.each_context(request),'title':'بایگانی گزارش‌های قیمت' if archive else 'گزارش‌های بررسی قیمت',
        'archive':archive,'archive_count':page.paginator.count if archive else older.count(),
        'batches':page if archive else ([latest] if latest else []),'page':page,'can_clear':archive and may_clear(request,site),
    })


@require_http_methods(['GET','POST'])
def report(request,site,pk):
    if not allowed(request,site):raise PermissionDenied
    batch=get_object_or_404(PriceReviewBatch,pk=pk,ready=True);write=allowed(request,site,True)
    pending=live_pending(batch).count()
    if request.method=='POST':
        if not write:raise PermissionDenied
        if len(request.POST.getlist('decision'))!=1:raise PermissionDenied
        do=request.POST.get('decision')
        if do=='confirm_all':
            return render(request,'admin/portal/price_confirm.html',{**site.each_context(request),'title':'تأیید همهٔ پیشنهادهای گزارش','batch':batch,'pending':pending})
        if do in ('add_draft','reject_draft','edit_draft'):
            from .source_drafts import decide_draft
            values=request.POST.getlist('event')
            if len(values)!=1 or not re.fullmatch(r'[1-9][0-9]{0,17}',values[0]):raise PermissionDenied
            try:changed=decide_draft(request,site,pk,int(values[0]),request.POST.get('stamp',''),do)
            except BusinessError as exc:
                messages.error(request,str(exc))
                if do=='edit_draft':return redirect(request.get_full_path()+f'#edit-event-{values[0]}')
            else:
                if not changed:messages.info(request,'این ردیف قبلاً تعیین تکلیف شده است.')
                elif do=='reject_draft':messages.success(request,'افزودن همین محصول رد شد.')
                else:messages.success(request,'همین محصول به‌صورت پیش‌نویس اضافه شد.')
            return redirect(request.get_full_path()+f'#event-{values[0]}')
        if do not in ('all','approve','reject','one','fixed'):raise PermissionDenied
        item=None;markup=fixed=None
        if do in ('approve','reject','one','fixed'):
            values=request.POST.getlist('item')
            if len(values)!=1 or not re.fullmatch(r'[1-9][0-9]{0,17}',values[0]):raise PermissionDenied
            item=get_object_or_404(batch.items,pk=int(values[0]),**({'status':'pending'} if do in ('approve','reject') else {}))
            try:
                if do=='fixed':fixed=toman_input(request.POST.get('sale_price'))
                elif do=='one':markup=ProfitPercentField().clean(request.POST.get('markup'))
            except ValidationError as exc:
                messages.error(request,exc.messages[0]);return redirect(request.get_full_path()+f'#edit-item-{item.pk}')
        n,s=decide(pk,item_pk=item.pk if item else None,markup=markup,fixed_sale=fixed,reject=do=='reject',actor=request.user,request=request,site=site)
        if item and n and do=='approve':messages.success(request,f'قیمت پیشنهادی «{item.label}» تأیید شد.')
        elif item and n and do=='reject':messages.success(request,f'پیشنهاد قیمت «{item.label}» رد شد.')
        elif item and n and fixed is not None:messages.success(request,f'فروش هر {fa_number(item.units)} عدد «{item.label}» روی {fa_number(fixed)} تومان ثبت شد.')
        elif item and not n:messages.info(request,'قیمت تازه‌ای ثبت نشد. وضعیت ردیف و قیمت فعلی محصول را ببینید.')
        else:messages.info(request,f'{fa_number(n)} تأیید شد · {fa_number(s)} قدیمی یا متعارض بود.')
        return redirect(request.get_full_path()+(f'#item-{item.pk}' if item else ''))
    from .catalog_changes import change_summary
    has_deltas=bool(batch.catalog_sources) or batch.changes.exists()
    mode=request.GET.get('show','events' if has_deltas else 'all');rows=batch.items.all()
    events=None
    if mode=='pending':rows=live_pending(batch)
    elif mode in ('events','changed') and has_deltas:
        mode='events';events=batch.changes.select_related('item__link')
    elif mode=='changed':
        from django.db.models import Q
        rows=rows.filter(~Q(observed=F('previous'))|Q(previous_units__isnull=False,units__isnull=False)&~Q(units=F('previous_units')))
    else:mode='all'
    if focus:=request.GET.get('item'):
        if not re.fullmatch('[1-9][0-9]{0,17}',focus):raise PermissionDenied
        rows=batch.items.filter(pk=int(focus));mode='item';events=None
    elif focus:=request.GET.get('event'):
        if not re.fullmatch('[1-9][0-9]{0,17}',focus):raise PermissionDenied
        events=batch.changes.filter(pk=int(focus)).select_related('item__link');mode='events'
    page=Paginator(events if events is not None else rows.select_related('link'),12).get_page(request.GET.get('page'))
    unlinked=[];frozen=batch.supplier_comparisons or {}
    if events is not None:
        items=[]
        for event in page:
            if event.item_id:
                i=display_row(event.item);i.event=event;items.append(i)
            else:
                event.supplier_comparison=frozen.get(f'e:{event.pk}');event.source_label=NAMES.get(event.source,event.source)
                event.edit_key=f'edit-event-{event.pk}';unlinked.append(event)
    else:items=[display_row(i) for i in page]
    if unlinked:
        from .source_drafts import prepare_drafts
        prepare_drafts(unlinked,request,site)
    products=site.get_model_admin(Product).get_queryset(request).in_bulk([i.product_id for i in items])
    for i in items:
        p=products.get(i.product_id)
        if i.editable and (not p or any(i.link.price_baseline.get(k)!=v for k,v in price_signature(p).items())):
            i.editable=False;i.current_label=LABEL['stale']
        i.live_sale=current_pack(p);i.live_units=p.price_per if p else None
        i.edit_key=f'edit-item-{i.pk}'
        i.badge_tone={'pending':'amber','applied':'green','rejected':'rose','conflict':'amber','unavailable':'rose'}.get(
            i.decision or (i.status if i.current_label!=LABEL['stale'] else 'stale'),'slate')
        if i.sale_after is not None and i.sale_before is not None and i.before_units and i.before_units==i.units:
            i.sale_delta=i.sale_after-i.sale_before;i.delta_amount=abs(i.sale_delta)
        i.supplier_comparison=frozen.get(str(i.link_id))
        i.has_live_mapping=bool(p and i.source==i.link.source and i.product_id==i.link.product_id)
    summary=change_summary(batch) if has_deltas else None
    return render(request,'admin/portal/price_report.html',{**site.each_context(request),'title':'بررسی تغییرات منابع','batch':batch,
        'pending':pending,'page':page,'items':items,'show':mode,'can_edit':write,
        'summary':summary['text'] if summary else '','change_heading':summary['title'] if summary else 'تغییرات منبع',
        'at_close':summary['proposals'] if summary else None,'unlinked':unlinked,'change_count':summary['total'] if summary else 0,
        'new_pending':live_pending(batch).filter(pk__in=batch.changes.filter(notice='quote').values('item_id')).count()
                      if batch.changes.filter(delta__isnull=False).exists() else None,
        'in_archive':PriceReviewBatch.objects.filter(ready=True,pk__gt=pk).exclude(kind='refresh').exists()})


@require_http_methods(['GET','POST'])
@transaction.atomic
def current_price(request,site,pk,item_pk):
    """From a closed/superseded review, edit today's selling price, not yesterday's observation."""
    if not allowed(request,site,True):raise PermissionDenied
    row=get_object_or_404(PriceReviewItem,pk=item_pk,batch_id=pk,batch__ready=True)
    locked=request.method=='POST'
    def scoped(model,pk):
        adm=site.get_model_admin(model)
        ids=adm.get_queryset(request).order_by().values('pk')
        qs=model.objects.filter(pk__in=ids)
        obj=get_object_or_404(qs.select_for_update() if locked else qs,pk=pk)
        if not adm.has_change_permission(request,obj):raise PermissionDenied
        return obj
    link=scoped(SourceProduct,row.link_id);p=scoped(Product,row.product_id)
    if p.pk!=link.product_id:raise PermissionDenied
    valid=p.price_currency=='TOMAN' and p.price_per>0
    sig=[request.user.pk,row.pk,p.pk,link.pk,price_signature(p)]
    salt='portal.current-sale-price'
    url=reverse('admin:price_review',args=[pk],query={'item':row.pk})
    old=current_pack(p)
    entered=str(old);error=''
    if locked and valid:
        entered=request.POST.get('sale_price','')[:32]
        try:
            if signing.loads(request.POST.get('stamp',''),salt=salt,max_age=1800)!=sig:raise signing.BadSignature
            amount=toman_input(request.POST.get('sale_price',''))
        except signing.BadSignature:error='قیمت فعلی یا مهلت فرم تغییر کرده است. مبلغ جدید را بررسی و دوباره ثبت کنید.'
        except ValidationError as exc:error=exc.messages[0]
        else:
            if p.fixed_sale!=amount:
                ProductSaleOverride.objects.update_or_create(product_id=p.pk,defaults={'amount':amount,'units':p.price_per})
                if link.review_status in ('pending','unchanged'):
                    link.review_status='conflict';link.proposed_price=None;link.save(update_fields=['review_status','proposed_price'])
                Audit.objects.create(actor=request.user,action='product.sale.fixed',object_ref=str(p.pk),
                                     details={'old':old,'new':amount,'units':p.price_per,'report':pk})
            messages.success(request,f'فروش فعلی «{p.name}»: {fa_number(amount)} تومان.');return redirect(url)
    return render(request,'admin/portal/current_sale.html',{**site.each_context(request),'title':'ویرایش قیمت فعلی محصول',
        'p':p,'old':old,'entered':entered,'valid':valid,'stamp':signing.dumps(sig,salt=salt),'report_url':url,
        'source_page':source_page(row,link),'error':error})
