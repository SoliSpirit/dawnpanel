"""Mobile Telegram review: one digest, a short index, then one price comparison."""
from html import escape,unescape
import re
from time import monotonic

from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count
from django.utils.encoding import iri_to_uri

from .models import OrderDelivery, PriceReviewBatch
from .notice_topics import subscribers,recipients
from .notice_links import staff_link
from .pack_basis import pack_change
from .price_sync import sync_source
from .pricing import BusinessError
from .review_queue import NAMES, batch_url, decide, digest_rows, display_row, live_pending,merchant_still_matches
from .supplier_clients import SupplierError
from .catalog_changes import PRICE_FIELDS,change_summary,changed_title,display_fields,excerpt_pair,observed_fields,overview,previous_quote
from .templatetags.ui import fa_datetime, fa_number

PER_PAGE = 5
CALLBACK = re.compile(r'pr:([1-9][0-9]{0,15}):([1-9][0-9]{0,7}):(home|events|event|pending|items|detail[pa]|(?:approve|reject|recheck)[hpa]|basis|u[1kf](?:_[a-f0-9]{20})?|ask|all|page|one):([0-9]{1,16})')


def button(batch, action, title, *, page=1, item=0):
    return {'text':title, 'callback_data':f'pr:{batch.pk}:{page}:{action}:{item}'}


def name(item, limit, *, alert=False):
    # Keep Persian half spaces, but don't let pasted direction controls reorder prices.
    text=' '.join(re.sub(r'[\x00-\x1f\x7f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]', ' ', item.alert_label if alert else item.label).split())
    return escape(text if len(text)<=limit else text[:limit-1].rstrip()+'…', quote=False)


def packet(lines, keyboard):
    return {'text':'\n'.join(lines), 'parse_mode':'HTML', 'reply_markup':{'inline_keyboard':keyboard},
            'link_preview_options':{'is_disabled':True}}


def visible_units(line):
    # Count user-visible UTF-16 units; HTML entities and our <b> tags are not content.
    return len(unescape(re.sub(r'</?b>', '', line)).encode('utf-16-le'))//2


def money(v):
    return 'ثبت نشده' if v is None else fa_number(v)


def comparison_lines(c):
    lines=[]
    for o in c['offers']:
        lines.append(f'<b>{escape(o["supplier"])}</b> · شناسهٔ {escape(o["id"])}')
        if o['price'] is not None:lines.append(f'{money(o["price"])} تومان برای {money(o["feed_units"])} عدد طبق منبع')
        if o['unit_source']:lines.append(o['unit_source']+(f' · {money(o["units"])} عدد' if o['units'] else ''))
        if 'normalized' in o:lines.append(f'برای {money(c["common"])} عدد: {money(o["normalized"])} تومان')
        lines.append(o['stock']+' · '+(o['when'] or 'بدون تاریخ')+(' · قدیمی' if o['stale'] else '')+
                     (' · آخرین بررسی کامل ناموفق' if o.get('failed') else ''))
    return [*lines,'',c['summary'],*([c['conditional']] if c.get('conditional') else []),
            *(['مقایسهٔ نرخ است؛ این تعداد خارج از محدودهٔ سفارش یکی از منابع است.'] if c.get('limit_note') else [])]


def current_suppliers(pk,uid,chat,kind):
    from .models import Product,SourceProduct
    from .supplier_compare import SOURCES,product_comparison
    if kind!='private' or chat!=uid or uid not in recipients():raise PermissionDenied
    p=Product.objects.filter(pk=pk).first()
    if not p:raise BusinessError('محصولی با این شناسه پیدا نشد.')
    link=SourceProduct.objects.filter(product_id=pk).first()
    lines=['<b>'+escape(' '.join(p.name.split())[:120])+'</b>'];keys=[]
    if link and link.source in SOURCES:
        c=product_comparison(link)
        lines+=['منبع اصلی این محصول: '+SOURCES[link.source],'',*comparison_lines(c)]
        for o in c['offers']:
            if o['url']:keys.append([{'text':'صفحهٔ پلن در '+o['supplier'],'url':iri_to_uri(o['url'])}])
        keys.append([{'text':'تنظیم تطبیق در پنل مدیریت','url':staff_link('admin:supplier_comparison',[pk])}])
    else:lines.append('بدون منبع متصل؛ قیمت این محصول در فروشگاه تعیین می‌شود.')
    return packet(lines,[*keys,[{'text':'مشخصات محصول','callback_data':f'aproductdetail_{pk}'}]])


def web(batch, item=None, *, editable=False):
    url=batch_url(batch.pk)
    if item:
        if editable:url=batch_url(batch.pk,query={'item':item.pk},fragment=f'edit-item-{item.pk}')
        else:url=staff_link('admin:current_sale_price',[batch.pk,item.pk])
    return {'text':'ویرایش قیمت در سایت' if item else 'باز کردن گزارش در سایت','url':url}


def item_controls(batch,i,view,page=1):
    """Always bind actions, including the digest's example, to its displayed observation."""
    keys=[]
    if i.status=='pending' and i.editable:
        keys.append([button(batch,'approve'+view,'✅ تأیید همین پیشنهاد',page=page,item=i.pk),
                     button(batch,'reject'+view,'❌ رد همین پیشنهاد',page=page,item=i.pk)])
    tools=[]
    if i.current_observation and i.source in NAMES:
        tools.append(button(batch,'recheck'+view,'🔄 بررسی مجدد قیمت',page=page,item=i.pk))
    if i.source_page:tools.append({'text':'صفحهٔ منبع','url':i.source_page})
    if tools:keys.append(tools)
    return keys


def digest(batch, notice=''):
    if batch.kind=='recheck' and not batch.changes.filter(notice='change').exists():
        only=batch.items.values_list('pk',flat=True).first()
        if only:return detail_card(batch,only,1,False,notice=notice)
    changed=batch.changes.exclude(notice='')
    scoped=changed.exists()
    qs=digest_rows(batch,live_pending(batch))
    counts=list(qs.order_by('source').values('source').annotate(n=Count('pk')))
    n=sum(r['n'] for r in counts)
    summary=change_summary(batch,alerts=scoped)
    title=summary['title'] if summary['total'] else 'بررسی قیمت منابع'
    lines=[f'<b>{title} · گزارش {fa_number(batch.pk)}</b>', fa_datetime(batch.created_at), '']
    if scoped or batch.catalog_sources:lines+=[summary['text'],'']
    if scoped and summary['proposals']!=n:lines.append(f'پیشنهاد تازه هنگام ثبت گزارش: {fa_number(summary["proposals"])}')
    lines+=[
           f'<b>{fa_number(n)} پیشنهاد قیمت منتظر تأیید</b>' if n else 'اکنون پیشنهاد قیمت قابل تأییدی در این بخش نیست.']
    if counts:lines.append('  ·  '.join(f'{escape(NAMES.get(r["source"],r["source"]))}: {fa_number(r["n"])}' for r in counts))
    first=qs.select_related('link').first() if n else None
    keys=[]
    events=changed if scoped else batch.changes
    for e in events.order_by('pk')[:3]:
        lines+=['',f'<b>{name(e,64,alert=scoped)}</b> · {NAMES.get(e.source,e.source)} #{escape(e.external_id)}',delta_amount(e,alert=scoped,brief=True)]
    if first:
        i=display_row(first)
        lines+=['','<b>اولین پیشنهاد</b>',name(i,80)+' · '+i.source_label+' #'+escape(i.link.external_id),
                f'هر {money(i.units)} عدد · تومان، پیش از مالیات',
                f'فروش هنگام بررسی: {money(i.sale_before)}',f'فروش پیشنهادی: <b>{money(i.sale_after)}</b>']
        keys.extend(item_controls(batch,i,'h'))
    if notice:lines+=['',notice]
    nav=[button(batch,'items','همهٔ محصولات')]
    if n:nav.insert(0,button(batch,'pending',f'فهرست {fa_number(n)} پیشنهاد'))
    bottom=[web(batch)]
    if n:bottom.insert(0,button(batch,'ask','تأیید همه…'))
    if first:keys.append([button(batch,'basis','تنظیم مبنای همین محصول',item=first.pk)])
    if scoped or batch.changes.exists():keys.insert(2,[button(batch,'events','مشاهدهٔ تغییرات منبع')])
    return packet(lines,[*keys,nav,bottom])


def index(batch,number,pending,notice=''):
    rows=digest_rows(batch,live_pending(batch)) if pending else batch.items.all()
    page=Paginator(rows,PER_PAGE).get_page(number)
    view='pending' if pending else 'items';detail='detailp' if pending else 'detaila'
    lines=['<b>پیشنهادهای منتظر تأیید</b>' if pending else '<b>همهٔ محصولات گزارش</b>',
           f'گزارش {fa_number(batch.pk)} · صفحهٔ {fa_number(page.number)} از {fa_number(page.paginator.num_pages)}']
    if notice:lines+=['',notice]
    keys=[];choices=[]
    if page.paginator.count:
        lines+=['','برای دیدن قیمت‌ها، شمارهٔ محصول را بزنید.']
        for n,i in enumerate(page,page.start_index()):
            lines.append(f'{fa_number(n)}. {name(i,64)}')
            choices.append(button(batch,detail,fa_number(n),page=page.number,item=i.pk))
        keys.append(choices)
    else:lines+=['','موردی برای نمایش نمانده است.']
    nav=[]
    if page.has_previous():nav.append(button(batch,view,'صفحهٔ قبل',page=page.number-1))
    if page.has_next():nav.append(button(batch,view,'صفحهٔ بعد',page=page.number+1))
    if nav:keys.append(nav)
    keys.append([button(batch,'home','خلاصهٔ گزارش')])
    return packet(lines,keys)


def delta_amount(e,*,alert=False,brief=False):
    def pack(price,units):return f'{money(price)} تومان / {money(units)} عدد'
    if not alert and (e.delta or {}).get('full_unchanged'):
        return 'بدون تغییر نسبت به فهرست کامل قبلی.\nاز آخرین بررسی تکی:\n'+delta_amount(e,alert=True,brief=brief)
    before,units,_=previous_quote(e,alert=alert)
    fields=display_fields(e,alert=alert)
    if fields:
        # Telegram limits messages after parsing HTML. Keep room for the
        # keyboard context, both supplier comparisons and supplementary emoji.
        limit=32 if brief else min(90, max(12,760//len(fields)))
        parts=[]
        used=0
        for field,a,b in (fields[:3] if brief else fields):
            a,b=excerpt_pair(a,b,limit)
            line=f'{field}: {escape(a,quote=False)} ← <b>{escape(b,quote=False)}</b>'
            used+=visible_units(line)+1
            if used>(350 if brief else 1900):break
            parts.append(line)
        if len(fields)>len(parts):parts.append(f'و {money(len(fields)-len(parts))} تغییر دیگر در پنل')
        if len(fields)==1 and fields[0][0]=='حضور در فهرست':
            if e.after is not None:parts.append('قیمت: '+pack(e.after,e.new_units)+(' · موجود' if e.available else ' · ناموجود'))
            elif before is not None:parts.append('آخرین قیمت: '+pack(before,units))
        elif e.new_units and any(k in observed_fields(e,alert) for k in PRICE_FIELDS):
            if units and units!=e.new_units:parts.append(f'مبنای قبلی: {money(units)} عدد · مبنای تازه: {money(e.new_units)} عدد')
            else:parts.append(f'قیمت منبع برای هر {money(e.new_units)} عدد است.')
        return '\n'.join(parts)
    parts=[]
    if before is not None:parts.append('قبلی: '+pack(before,units))
    if e.after is not None:parts.append('تازه: '+pack(e.after,e.new_units)+(' · موجود' if e.available else ' · ناموجود'))
    else:parts.append('دیگر در فهرست منبع نیست.')
    return '\n'.join(parts)


def change_cards(batch,number,target,*,alerts=False):
    events=batch.changes.exclude(notice='') if alerts else batch.changes.all()
    if target:
        e=events.filter(pk=target).first()
        if not e:raise PermissionDenied
        keys=[]
        page_url=e.alert_page if alerts else e.page_url
        if page_url:keys.append([{'text':'صفحهٔ منبع','url':iri_to_uri(page_url)}])
        keys.append([{'text':'بررسی همین تغییر در پنل','url':batch_url(batch.pk,query={'event':e.pk})}])
        if e.item_id:keys.append([button(batch,'detaila','مقایسه و بررسی قیمت فروش',item=e.item_id)])
        keys.append([button(batch,'events','بازگشت به تغییرات',page=number)])
        c=(batch.supplier_comparisons or {}).get(str(e.item.link_id) if e.item_id else f'e:{e.pk}')
        return packet([f'<b>{name(e,100,alert=alerts)}</b>',NAMES.get(e.source,e.source),
                       'شناسهٔ منبع: '+escape(e.external_id),'',delta_amount(e,alert=alerts),
                       *(['','<b>مقایسه هنگام بستن گزارش</b>',*comparison_lines(c)] if c else [])],keys)
    page=Paginator(events,PER_PAGE).get_page(number)
    lines=[f'<b>تغییرات منبع · گزارش {money(batch.pk)}</b>',overview(batch,alerts=alerts),f'صفحهٔ {money(page.number)} از {money(page.paginator.num_pages)}','']
    choices=[]
    for n,e in enumerate(page,page.start_index()):
        title=changed_title(e,alert=alerts)
        lines.append(f'{money(n)}. {name(e,54,alert=alerts)} · {title if len(title)<=95 else title[:94]+"…"}')
        choices.append(button(batch,'event',money(n),page=page.number,item=e.pk))
    keys=[choices] if choices else []
    nav=[]
    if page.has_previous():nav.append(button(batch,'events','صفحهٔ قبل',page=page.number-1))
    if page.has_next():nav.append(button(batch,'events','صفحهٔ بعد',page=page.number+1))
    if nav:keys.append(nav)
    return packet(lines,[*keys,[button(batch,'home','خلاصهٔ گزارش')]])


def requested_changes(user,data):
    """On-demand, read-only navigation. Approval buttons remain tied to delivered reports."""
    m=re.fullmatch(r'cd:([0-9]{1,16}):([1-9][0-9]{0,6}):([0-9]{1,16})',data or '')
    if user not in recipients() or not m:raise PermissionDenied
    pk,page,target=map(int,m.groups())
    batches=PriceReviewBatch.objects.filter(ready=True).exclude(kind='refresh').order_by('-pk')
    if not pk:
        p=Paginator(batches,7).get_page(page)
        keys=[[{'text':f'گزارش {money(b.pk)} · {fa_datetime(b.created_at)}','callback_data':f'cd:{b.pk}:1:0'}] for b in p]
        nav=[]
        if p.has_previous():nav.append({'text':'صفحهٔ قبل','callback_data':f'cd:0:{p.previous_page_number()}:0'})
        if p.has_next():nav.append({'text':'صفحهٔ بعد','callback_data':f'cd:0:{p.next_page_number()}:0'})
        return packet(['<b>گزارش‌های منبع</b>', 'یک گزارش را برای دیدن تغییرات باز کنید.' if keys else 'هنوز گزارشی آماده نیست.'],
                      [*keys,*([nav] if nav else []),[{'text':'پنل ربات','callback_data':'apanel_main'}]])
    b=batches.filter(pk=pk).first()
    if not b:raise BusinessError('این گزارش دیگر در دسترس نیست.')
    listing={'text':'فهرست گزارش‌ها','callback_data':'cd:0:1:0'}
    def open_report(item=0):
        return {'text':'مقایسه و تصمیم‌گیری در پنل','url':batch_url(pk,query={'item':item} if item else None)}
    if not b.catalog_sources and not b.changes.exists():return packet([f'گزارش {money(pk)}','این گزارش تغییر ثبت‌شده‌ای در فهرست منبع ندارد.'],[[open_report()],[listing]])
    card=change_cards(b,page,target)
    for buttons in card['reply_markup']['inline_keyboard']:
        for j,v in enumerate(buttons):
            if 'callback_data' not in v:continue
            _,_,pg,verb,idx=v['callback_data'].split(':')
            if verb=='detaila':buttons[j]=open_report(int(idx))
            elif verb=='home':buttons[j]=listing
            else:v['callback_data']=f'cd:{pk}:{pg}:{idx}'
    if not target:card['reply_markup']['inline_keyboard'].insert(-1,[open_report()])
    return card
def detail_card(batch,pk,page,pending,*,notice=''):
    item=batch.items.select_related('link').annotate(merchant_matches=merchant_still_matches()).filter(pk=pk).first()
    if not item:raise BusinessError('محصول در این گزارش نیست.')
    i=display_row(item)
    lines=[f'<b>{name(i,110)}</b>',f'{escape(i.source_label)} #{escape(i.link.external_id)} · گزارش {fa_number(batch.pk)}']
    if batch.kind=='recheck':lines+=['بررسی مجدد · '+fa_datetime(i.observed_at)]
    if batch.kind=='recheck' and (e:=batch.changes.filter(item=i).first()):
        lines+=['',delta_amount(e,alert=True,brief=True)]
    if i.units:lines.append(f'مبنای قیمت: هر {money(i.units)} عدد')
    if i.feed_units and i.feed_units!=i.units:lines.append(f'تعداد اعلام‌شدهٔ منبع: {money(i.feed_units)}')
    lines+=[i.current_label]
    if notice:lines+=['',notice]
    before=f' · هر {money(i.before_units)} عدد' if i.before_units and i.before_units!=i.units else ''
    if i.sale_before is not None and not i.before_units:before=' · مبنای فروش ثبت نشده'
    lines+=['','<b>فروش پیش از مالیات</b> · تومان',f'هنگام بررسی: {money(i.sale_before)}{before}']
    if i.sale_after is not None:
        label={'applied':'تأییدشده','rejected':'پیشنهاد ردشده'}.get(i.decision,'پیشنهادی')
        lines.append(f'{label}: <b>{money(i.sale_after)}</b>')
    lines+=['','<b>قیمت منبع</b> · تومان']
    prev=f' · هر {money(i.previous_units)} عدد' if i.previous_units and i.previous_units!=i.units else ''
    if i.previous is not None and not i.previous_units:prev=' · مبنای قبلی ثبت نشده'
    if i.previous==i.observed and i.observed is not None and not prev:lines.append(f'بدون تغییر: {money(i.observed)}')
    else:lines.extend([f'قبلی: {money(i.previous)}{prev}',f'تازه: {money(i.observed)}'])
    if c:=(batch.supplier_comparisons or {}).get(str(i.link_id)):
        lines+=['','<b>مقایسه هنگام بستن گزارش</b>',*comparison_lines(c)]
    keys=item_controls(batch,i,'p' if pending else 'a',page)
    if not i.source_page:lines.append('لینک صفحهٔ منبع در دسترس نیست.')
    if notice and (i.decision or not i.current_observation):
        next_pk=digest_rows(batch,live_pending(batch)).exclude(pk=i.pk).values_list('pk',flat=True).first()
        if next_pk:keys.insert(0,[button(batch,'detailp','پیشنهاد بعدی ←',item=next_pk)])
    keys.append([button(batch,'basis','تنظیم مبنای قیمت',item=i.pk),web(batch,i,editable=i.editable)])
    keys.append([{'text':'قیمت فروش در ربات','callback_data':f'aeditprod_sale_{i.product_id}'},
                 {'text':'موجودی در ربات','callback_data':f'aeditprod_stock_{i.product_id}'}])
    keys.append([{'text':'منبع اصلی و مقایسهٔ فعلی','callback_data':f'sc:{i.product_id}'}])
    if batch.kind!='recheck':
        keys.append([button(batch,'pending' if pending else 'items','فهرست محصولات',page=page),
                     button(batch,'home','خلاصهٔ گزارش')])
    return packet(lines,keys)


def recheck(batch,i,page,view,user_id,message_id,root):
    # sync_source does the bounded supplier I/O outside transactions. Its new
    # one-item report uses the ordinary durable outbox and its own message ID.
    error=''
    try:
        result=sync_source(i.source,link_ids=[i.link_id],recheck_item=i,telegram_admin_id=user_id,
                           reply_binding={'root':root,'recipient':user_id,'message':message_id},deadline=monotonic()+35)
    except BusinessError as exc:error=escape(str(exc))
    except SupplierError:error='دریافت قیمت از منبع موفق نبود. دوباره تلاش کنید.'
    if user_id not in subscribers('price_review'):raise PermissionDenied
    if error:
        if not batch.items.filter(pk=i.pk).exists():raise BusinessError('این گزارش دیگر در بایگانی نیست.')
        return detail_card(batch,i.pk,page,view!='a',notice=error)
    fresh=result['review_batch']
    if not result['new_changes']:
        reply=PriceReviewBatch.objects.get(pk=fresh,ready=True,kind='recheck')
        return detail_card(reply,reply.items.get().pk,1,False,notice='بررسی مجدد انجام شد؛ منبع تغییری نکرده است.')
    text=f'تغییر منبع در گزارش {fa_number(fresh)} ثبت شد.'
    return packet(['<b>بررسی مجدد انجام شد</b>',name(i,110),'',text],
                  [[{'text':'مشاهدهٔ نتیجه در سایت','url':batch_url(fresh)}],
                   [button(batch,'home','بازگشت به گزارش '+fa_number(batch.pk))]])


def telegram_digest(batch_pk):
    batch=PriceReviewBatch.objects.filter(pk=batch_pk,ready=True).first()
    if not batch:return {'text':'این گزارش دیگر در دسترس نیست.'}
    return digest(batch)


def pack_card(batch,pk,action,user):
    i=batch.items.filter(pk=pk).first()
    if not i:raise PermissionDenied
    code,_,proof=action.partition('_')
    choice={'basis':None,'u1':1,'uk':1000,'uf':'feed'}[code]
    back=[button(batch,'detaila','بازگشت به محصول',item=pk)]
    try:d=pack_change(i.product_id,choice,telegram_id=user,item=i,proof=proof or None)
    except BusinessError as exc:
        return packet([escape(str(exc))],[[button(batch,'basis','مشاهدهٔ مبنای فعلی',item=pk)],back])
    if proof:return packet([f'<b>{name(i,80)}</b>',f'مبنای فعلی: {money(d["pack"])} تومان برای هر {money(d["units"])} عدد.',
                            'برای دریافت پیشنهاد با این مبنا، قیمت منبع را دوباره بررسی کنید.'],[back])
    lines=[f'<b>{name(i,80)}</b>',f'فروش فعلی: {money(d["pack"])} تومان برای هر {money(d["old"])} عدد، پیش از مالیات.']
    if choice is not None:
        lines+=['',f'مبنای جدید: هر {money(d["units"])} عدد · مبلغ بسته ثابت می‌ماند.',
                f'سفارش {money(d["min_order"])} عددی با مالیات: از {money(d["before"])} به <b>{money(d["after"])} تومان</b>.']
        return packet(lines,[[button(batch,code+'_'+d['proof'],'ثبت مبنای قیمت',item=pk)],[button(batch,'basis','بازگشت',item=pk)]])
    keys=[[button(batch,'u1','تکی · ۱ عدد',item=pk),button(batch,'uk','بستهٔ ۱٬۰۰۰ عددی',item=pk)],
           [{'text':'تعداد دلخواه در سایت','url':staff_link('admin:pack_editor',[i.product_id])}]]
    if d['feed']:keys[1].append(button(batch,'uf',f'مبنای منبع · {money(d["feed"])}',item=pk))
    return packet(lines+['','تعداد مبنای قیمت را برای پیش‌نمایش انتخاب کن:'],[*keys,back])


def telegram_action(user_id,chat_id,chat_type,message_id,data):
    match=CALLBACK.fullmatch(data or '')
    if not match or chat_type!='private' or user_id!=chat_id or user_id not in subscribers('price_review'):raise PermissionDenied
    raw_pk,raw_page,action,raw_target=match.groups()
    batch=PriceReviewBatch.objects.filter(pk=int(raw_pk),ready=True).first()
    if not batch:
        if OrderDelivery.objects.filter(operation__topic='price_review',operation__reference=raw_pk,recipient=user_id,
                                        state='sent',message_id=message_id).exists():
            return packet(['این گزارش دیگر در بایگانی نیست.'],[[{'text':'گزارش‌های منبع','callback_data':'cd:0:1:0'}]])
        raise PermissionDenied
    root=batch.pk
    if batch.reply_binding:
        b=batch.reply_binding
        if batch.kind!='recheck' or (b['recipient'],b['message'])!=(user_id,message_id):raise PermissionDenied
        root=b['root']
    if not OrderDelivery.objects.filter(operation__topic='price_review',operation__reference=str(root),recipient=user_id,
                                        state='sent',message_id=message_id).exists():raise PermissionDenied
    page=int(raw_page);target=int(raw_target)
    item_action=action.startswith(('approve','reject','recheck','detail','u')) or action in ('one','basis','event')
    if item_action!=bool(target):raise PermissionDenied
    if action in ('event','events'):return change_cards(batch,page,target,alerts=batch.changes.exclude(notice='').exists())
    if action=='basis' or action.startswith('u'):return pack_card(batch,target,action,user_id)
    if action in ('detailp','detaila','one'):
        # Old messages' «تأیید ۱ · نام محصول» now open its comparison first.
        return detail_card(batch,target,page,action=='detailp')
    if action=='ask':
        n=digest_rows(batch,live_pending(batch)).count()
        if not n:return digest(batch)
        return packet(['<b>تأیید گروهی قیمت‌ها</b>','',
                       f'{fa_number(n)} پیشنهاد معتبر در تمام صفحه‌های گزارش {fa_number(batch.pk)} تأیید شود؟',
                       'روش قیمت‌گذاری هر محصول حفظ می‌شود.'],
                      [[button(batch,'all','بله، تأیید همه')],[button(batch,'home','بازگشت')]])
    if action=='all':
        n,s=decide(batch.pk,telegram_id=user_id)
        return digest(batch, f'تأیید شد: {fa_number(n)} · قدیمی یا متعارض: {fa_number(s)}')
    if action.startswith(('approve','reject','recheck')):
        i=batch.items.filter(pk=target).first()
        if not i:raise PermissionDenied
        if action.startswith('recheck'):return recheck(batch,i,page,action[-1],user_id,message_id,root)
        if i.status!='pending':raise PermissionDenied
        rejecting=action.startswith('reject')
        n,_=decide(batch.pk,item_pk=i.pk,telegram_id=user_id,reject=rejecting)
        notice='پیشنهاد رد شد. قیمت فروش تغییر نکرد.' if rejecting else 'قیمت پیشنهادی تأیید شد.'
        return detail_card(batch,i.pk,page,action[-1]!='a',notice=notice if n else 'این پیشنهاد قبلاً بررسی شده یا دیگر معتبر نیست.')
    if action=='home':return digest(batch)
    return index(batch,page,action=='pending')  # includes legacy 'page'
