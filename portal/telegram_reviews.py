"""Mobile Telegram review: a short alert opens the exact change or price decision."""
from collections import Counter
from html import escape,unescape
import re
from time import monotonic

from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.utils.encoding import iri_to_uri

from .models import OrderDelivery, PriceReviewBatch
from .notice_topics import subscribers,recipients
from .notice_links import staff_link
from .pack_basis import pack_change
from .price_sync import sync_source
from .pricing import BusinessError
from .review_queue import NAMES, batch_url, decide, digest_rows, display_row, live_pending,merchant_still_matches,reviewed_sale,sale
from .supplier_clients import SupplierError
from .catalog_changes import PRICE_FIELDS,changed_title,display_fields,excerpt_pair,grouped_fields,observed_fields,overview,previous_quote
from .templatetags.ui import fa_datetime, fa_number

PER_PAGE = 10
PRICE_PREVIEWS = 2
CALLBACK = re.compile(r'pr:([1-9][0-9]{0,15}):([1-9][0-9]{0,7}):(home|events|event|pending|items|detail[pa]|(?:approve|reject|recheck)[hpa]|basis|u[1kf](?:_[a-f0-9]{20})?|ask|all|page|one):([0-9]{1,16})')
ORIGINAL = re.compile(r'cr:([1-9][0-9]{0,15}):([0-9]{1,16})')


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
    return {'text':'ویرایش قیمت در سایت' if item else 'گزارش در پنل','url':url}


def item_controls(batch,i,view,page=1):
    """Always bind actions to the observation shown on the detail card."""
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


_TOPICS={'added':'محصول جدید','discovered':'تازه شناسایی‌شده','removed':'حذف از منبع',
         'price':'تغییر قیمت','basis':'تغییر مبنای قیمت','availability':'تغییر موجودی',
         'eta':'تغییر زمان تکمیل','edited':'تغییر مشخصات'}


def _topics(event,alerts):
    delta=event.delta or {}
    if alerts:delta=delta.get('latest',delta)
    kind=delta.get('kind',event.kind)
    if kind in ('added','removed','discovered'):return {kind}
    fields=set(delta.get('fields',{}))
    if not fields:return {kind if kind in _TOPICS else 'edited'}
    topics=set()
    for topic,keys in (('price',PRICE_FIELDS),('basis',('basis',)),('availability',('available',)),('eta',('eta',))):
        if fields.intersection(keys):
            topics.add(topic);fields.difference_update(keys)
    if fields:topics.add('edited')
    return topics


def _price_pair(heading,before,after,old_units,new_units,*,labels=('قیمت قبلی','قیمت جدید')):
    same_pack=bool(old_units and old_units==new_units)
    def amount(value,units):
        if value is None:return 'ثبت نشده'
        text=f'{money(value)} تومان'
        if same_pack:return text
        return text+(f' · هر {money(units)} عدد' if units else ' · تعداد مبنا ثبت نشده')
    lines=[heading+(f' · هر {money(new_units)} عدد' if same_pack else ''),
           f'{labels[0]}: {amount(before,old_units)}',f'{labels[1]}: <b>{amount(after,new_units)}</b>']
    if same_pack and before is not None and after is not None and after!=before:
        direction='📈 افزایش' if after>before else '📉 کاهش'
        lines.append(f'{direction}: {money(abs(after-before))} تومان')
    return lines


def _source_prices(e,alert):
    """Render frozen supplier observations, not the current merchant base or a full-feed substitute."""
    fields=observed_fields(e,alert)
    before,old_units,_=previous_quote(e,alert=alert)
    lines=[]
    if 'price' in fields or 'basis' in fields or (not fields and _topics(e,alert) & {'price','basis'}):
        lines=_price_pair('قیمت منبع',before,e.after,old_units,e.new_units)
    # Distinct regular/sale prices are not necessarily the effective quote. Identical
    # before/after pairs are already grouped, with the effective price first.
    for label,key,pair in grouped_fields(fields):
        if key not in ('regular_price','sale_price'):continue
        if not all(v in ('',None) or re.fullmatch(r'[0-9]{1,12}',str(v)) for v in pair):continue
        a,b=(None if v in ('',None) else int(v) for v in pair)
        if lines:lines.append('')
        lines.extend(_price_pair(label+' منبع',a,b,old_units,e.new_units))
    return lines


def _sale_preview(e,alert):
    i=e.item  # Caller has selected the live proposal for this exact event.
    before=i.fixed_before if i.fixed_before is not None else sale(i.base,i.markup)
    after=reviewed_sale(i)
    old_units=i.sale_units or i.units
    prior,pack,_=previous_quote(e,alert=alert)
    if (before,after,old_units,i.units)==(prior,e.after,pack,e.new_units):return []
    if i.fixed_before is not None and old_units==i.units:
        return [f'فروش ثابت پیش از مالیات: <b>{money(after)} تومان</b> برای هر {money(i.units)} عدد (بدون تغییر)']
    return _price_pair('فروش پیش از مالیات',before,after,old_units,i.units,labels=('فروش قبلی','فروش پیشنهادی'))


def review_entry(batch,item=None):
    """Same scope as the writer. An unrelated pending price isn't part of an ETA alert."""
    pending=digest_rows(batch,live_pending(batch))
    if item is not None:
        pending=pending.filter(pk=item)
    ids=list(pending.order_by('pk').values_list('pk',flat=True))
    if ids:return f'⏳ {money(len(ids))} پیشنهاد قیمت در انتظار تأیید',ids
    rows=digest_rows(batch,batch.items.filter(status='pending'))
    if item is not None:rows=rows.filter(pk=item)
    decisions=set(rows.order_by().values_list('decision',flat=True).distinct())
    if not decisions:text='اطلاع‌رسانی؛ پیشنهاد قیمت تازه‌ای برای تأیید ندارد.'
    elif decisions=={'applied'}:text='قیمت تأیید و اعمال شده است.'
    elif decisions=={'rejected'}:text='پیشنهاد قیمت رد شده است.'
    elif decisions<={'applied','rejected'}:text='همهٔ پیشنهادهای قیمت بررسی شده‌اند.'
    else:text='پیشنهاد فعالی نمانده است؛ این قیمت قبلاً بررسی شده یا دیگر معتبر نیست.'
    return text,ids


def review_button(batch,ids,*,archive=False):
    target=ids[0] if len(ids)==1 else 0
    if archive:return {'text':'باز کردن پیام اصلی برای تأیید','callback_data':f'cr:{batch.pk}:{target}'}
    label='بررسی و تأیید قیمت' if target else f'بررسی و تأیید {money(len(ids))} پیشنهاد'
    return button(batch,'detailp' if target else 'pending',label,item=target)


def digest(batch, notice=''):
    alerts=batch.changes.exclude(notice='').exists()
    events=list((batch.changes.exclude(notice='') if alerts else batch.changes.all()).order_by('pk'))
    status,ids=review_entry(batch)
    sources={e.source for e in events} or set(batch.catalog_sources or {}) or set(
        batch.items.order_by().values_list('source',flat=True).distinct())
    source=' و '.join(NAMES[s] for s in sorted(sources) if s in NAMES)
    label='بررسی مجدد' if batch.kind=='recheck' else 'گزارش'
    lines=[f'📋 <b>{label} {fa_number(batch.pk)}</b>'+(' · '+source if source else '')]
    if events:
        changes=[(e,_topics(e,alerts)) for e in events]
        counts=Counter(topic for _,topics in changes for topic in topics)
        single=len(events)==1
        if single:
            lines.append(f'<b>{name(events[0],82,alert=alerts)}</b>')
        else:
            labels=[f'{text}: {money(counts[k])}' for k,text in _TOPICS.items() if counts[k]]
            lines.extend(' · '.join(labels[i:i+3]) for i in range(0,len(labels),3))
        eligible=set(ids)
        prices=[e for e,topics in changes if topics & {'price','basis'}]
        prices.sort(key=lambda e:e.item_id not in eligible)
        previewed=False
        for e in prices[:PRICE_PREVIEWS]:
            quote=_source_prices(e,alerts)
            if not quote:continue
            previewed=True
            lines.append('')
            if not single:
                supplier=' · '+NAMES[e.source] if len(sources)>1 and e.source in NAMES else ''
                lines.append(f'<b>{name(e,64,alert=alerts)}</b>'+supplier)
            lines.extend(quote)
            if single and e.item_id in eligible and (retail:=_sale_preview(e,alerts)):lines+=['',*retail]
        if single:
            remaining=counts.keys()-({'price','basis'} if previewed else set())
            others=[label for k,label in _TOPICS.items() if k in remaining]
            if others:lines.append(' · '.join(others))
        if len(prices)>PRICE_PREVIEWS:lines.append(f'مقایسهٔ {money(len(prices)-PRICE_PREVIEWS)} محصول دیگر در «جزئیات تغییرات».')
        if prices:lines.append('')
    elif not ids:lines.append('تغییری ثبت نشد.')
    lines.append(status)
    if notice:lines.append(notice)
    choices=[]
    if len(events)==1:choices.append(button(batch,'event','جزئیات تغییر',item=events[0].pk))
    elif events:choices.append(button(batch,'events','جزئیات تغییرات'))
    more=[web(batch)]
    if batch.items.exists():more.insert(0,button(batch,'items','محصولات گزارش'))
    return packet(lines,([[review_button(batch,ids)]] if ids else [])+([choices] if choices else [])+[more])


def index(batch,number,pending,notice=''):
    rows=digest_rows(batch,live_pending(batch)) if pending else batch.items.all()
    page=Paginator(rows,PER_PAGE).get_page(number)
    view='pending' if pending else 'items';detail='detailp' if pending else 'detaila'
    lines=['<b>پیشنهادهای منتظر تأیید</b>' if pending else '<b>همهٔ محصولات گزارش</b>',
           f'گزارش {fa_number(batch.pk)} · صفحهٔ {fa_number(page.number)} از {fa_number(page.paginator.num_pages)}']
    if notice:lines+=['',notice]
    keys=[]
    if not pending or not page.paginator.count:
        status,ids=review_entry(batch)
        lines.append(status)
        if ids:keys.append([review_button(batch,ids)])
    if page.paginator.count:
        for i in page:
            keys.append([button(batch,detail,unescape(name(i,52)),page=page.number,item=i.pk)])
    else:lines+=['','موردی برای نمایش نمانده است.']
    nav=[]
    if page.has_previous():nav.append(button(batch,view,'صفحهٔ قبل',page=page.number-1))
    if page.has_next():nav.append(button(batch,view,'صفحهٔ بعد',page=page.number+1))
    if nav:keys.append(nav)
    if pending and page.paginator.count>1:keys.append([button(batch,'ask','تأیید همهٔ پیشنهادها…')])
    keys.append([button(batch,'home','خلاصهٔ گزارش')])
    return packet(lines,keys)


def delta_amount(e,*,alert=False,brief=False):
    def pack(price,units):return f'{money(price)} تومان / {money(units)} عدد'
    if not alert and (e.delta or {}).get('full_unchanged'):
        return 'بدون تغییر نسبت به فهرست کامل قبلی.\nاز آخرین بررسی تکی:\n'+delta_amount(e,alert=True,brief=brief)
    if observed_fields(e,alert).keys()=={'price'}:
        return '\n'.join(_source_prices(e,alert))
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


def change_cards(batch,number,target,*,alerts=False,archive_user=None):
    archive=archive_user is not None
    def nav(action,label,pg=1,idx=0):
        if archive:return {'text':label,'callback_data':f'cd:{batch.pk}:{pg}:{idx}'}
        return button(batch,action,label,page=pg,item=idx)
    def card(lines,keys,item=None):
        status,ids=review_entry(batch,item)
        if ids and (not archive or archive_user in subscribers('price_review') and original_receipts(batch,archive_user).exists()):
            keys.insert(0,[review_button(batch,ids,archive=archive)])
        elif ids and archive:
            lines.append('برای این حساب پیام اصلی در دسترس نیست؛ قیمت را در پنل سایت بررسی کنید.')
        if archive:
            lines.insert(1,'بایگانی فقط‌خواندنی · تصمیم‌گیری در پیام اصلی یا پنل سایت')
        return packet([*lines,'',status],keys)
    events=batch.changes.exclude(notice='') if alerts else batch.changes.all()
    if target:
        e=events.filter(pk=target).first()
        if not e:raise PermissionDenied
        keys=[]
        page_url=e.alert_page if alerts else e.page_url
        if page_url:keys.append([{'text':'صفحهٔ منبع','url':iri_to_uri(page_url)}])
        keys.append([{'text':'🆕 بررسی و ویرایش محصول جدید پیش از انتشار' if e.kind in ('added','discovered') and not e.item_id else 'بررسی همین تغییر در پنل',
                      'url':batch_url(batch.pk,query={'event':e.pk})}])
        if e.item_id:
            keys.append([{'text':'مقایسه و تصمیم‌گیری در پنل','url':batch_url(batch.pk,query={'item':e.item_id})}
                         if archive else button(batch,'detaila','جزئیات قیمت فروش',item=e.item_id)])
        keys.append([nav('events','بازگشت به تغییرات',pg=number)])
        c=(batch.supplier_comparisons or {}).get(str(e.item.link_id) if e.item_id else f'e:{e.pk}')
        return card([f'<b>{name(e,100,alert=alerts)}</b>',NAMES.get(e.source,e.source),
                       'شناسهٔ منبع: '+escape(e.external_id),'',delta_amount(e,alert=alerts),
                       *(['','<b>مقایسه هنگام بستن گزارش</b>',*comparison_lines(c)] if c else [])],keys,e.item_id or 0)
    page=Paginator(events,PER_PAGE).get_page(number)
    lines=[f'<b>تغییرات منبع · گزارش {money(batch.pk)}</b>',overview(batch,alerts=alerts),f'صفحهٔ {money(page.number)} از {money(page.paginator.num_pages)}','']
    choices=[]
    for n,e in enumerate(page,page.start_index()):
        title=changed_title(e,alert=alerts)
        lines.append(f'{money(n)}. {name(e,54,alert=alerts)} · {title if len(title)<=95 else title[:94]+"…"}')
        choices.append(nav('event',money(n),pg=page.number,idx=e.pk))
    keys=[choices] if choices else []
    pages=[]
    if page.has_previous():pages.append(nav('events','صفحهٔ قبل',pg=page.number-1))
    if page.has_next():pages.append(nav('events','صفحهٔ بعد',pg=page.number+1))
    if pages:keys.append(pages)
    if archive:keys.extend([[web(batch)],[{'text':'فهرست گزارش‌ها','callback_data':'cd:0:1:0'}]])
    else:keys.append([button(batch,'home','خلاصهٔ گزارش')])
    return card(lines,keys)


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
        return packet(['<b>بایگانی گزارش‌های منبع</b>', 'گزارش را باز کنید؛ برای قیمت‌های قابل تأیید، راه بازگشت به پیام اصلی نشان داده می‌شود.' if keys else 'هنوز گزارشی آماده نیست.'],
                      [*keys,*([nav] if nav else []),[{'text':'پنل ربات','callback_data':'apanel_main'}]])
    b=batches.filter(pk=pk).first()
    if not b:raise BusinessError('این گزارش دیگر در دسترس نیست.')
    return change_cards(b,page,target,archive_user=user)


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
    stale_price=i.status=='pending' and not i.editable and i.decision not in ('applied','rejected')
    if stale_price:
        lines.append('این قیمت دیگر قابل تأیید نیست. برای دیدن قیمت فعلی، گزارش تازه‌تر را باز کنید.')
    if notice:lines+=['',notice]
    before=f' · هر {money(i.before_units)} عدد' if i.before_units and i.before_units!=i.units else ''
    if i.sale_before is not None and not i.before_units:before=' · مبنای فروش ثبت نشده'
    lines+=['','<b>فروش پیش از مالیات</b> · تومان',f'فروش هنگام بررسی: {money(i.sale_before)}{before}']
    if i.sale_after is not None:
        label={'applied':'تأییدشده','rejected':'پیشنهاد ردشده'}.get(i.decision,'پیشنهادی')
        lines.append(f'{label}: <b>{money(i.sale_after)}</b>')
    lines+=['','<b>قیمت منبع</b> · تومان']
    prev=f' · هر {money(i.previous_units)} عدد' if i.previous_units and i.previous_units!=i.units else ''
    if i.previous is not None and not i.previous_units:prev=' · مبنای قبلی ثبت نشده'
    if i.previous==i.observed and i.observed is not None and not prev:lines.append(f'بدون تغییر: {money(i.observed)}')
    else:lines.extend([f'قیمت قبلی: {money(i.previous)}{prev}',f'قیمت جدید: <b>{money(i.observed)}</b>'])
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
    if stale_price:
        keys.append([{'text':'گزارش‌های تازه','callback_data':'cd:0:1:0'},
                     {'text':'قیمت‌های منتظر تأیید در سایت','url':staff_link('admin:portal_sourceproduct_changelist',
                         query={'review_status__exact':'pending'})}])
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


def sent_receipts(pk,user):
    return OrderDelivery.objects.filter(operation__topic='price_review',operation__reference=str(pk),
                                        recipient=user,state='sent',message_id__gt=0)


def original_receipts(batch,user):
    binding=batch.reply_binding
    if binding is None:return sent_receipts(batch.pk,user)
    if (batch.kind!='recheck' or not isinstance(binding,dict) or binding.get('recipient')!=user or
            not all(type(binding.get(k)) is int and binding[k]>0 for k in ('root','message'))):
        return OrderDelivery.objects.none()
    return sent_receipts(binding['root'],user).filter(message_id=binding['message'])


def locate_review(user,chat,kind,data):
    """Resolve archive navigation to a read operation on the actual delivery, never a write."""
    m=ORIGINAL.fullmatch(data or '')
    if not m or kind!='private' or user!=chat or user not in subscribers('price_review'):raise PermissionDenied
    batch=PriceReviewBatch.objects.filter(pk=int(m[1]),ready=True).exclude(kind='refresh').first()
    if not batch:raise BusinessError('این گزارش دیگر در بایگانی نیست.')
    mid=original_receipts(batch,user).order_by('-pk').values_list('message_id',flat=True).first()
    if not mid:raise PermissionDenied
    status,ids=review_entry(batch,int(m[2]) or None)
    if not ids:raise BusinessError(status)
    return mid,review_button(batch,ids)['callback_data']


def telegram_action(user_id,chat_id,chat_type,message_id,data):
    match=CALLBACK.fullmatch(data or '')
    if not match or chat_type!='private' or user_id!=chat_id or user_id not in subscribers('price_review'):raise PermissionDenied
    raw_pk,raw_page,action,raw_target=match.groups()
    batch=PriceReviewBatch.objects.filter(pk=int(raw_pk),ready=True).first()
    if not batch:
        if sent_receipts(raw_pk,user_id).filter(message_id=message_id).exists():
            return packet(['این گزارش دیگر در بایگانی نیست.'],[[{'text':'گزارش‌های منبع','callback_data':'cd:0:1:0'}]])
        raise PermissionDenied
    if not original_receipts(batch,user_id).filter(message_id=message_id).exists():raise PermissionDenied
    root=batch.pk if batch.reply_binding is None else batch.reply_binding['root']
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
        notice=f'تأیید شد: {fa_number(n)} · قدیمی یا متعارض: {fa_number(s)}'
        return {**digest(batch,notice),'decision_notice':notice}
    if action.startswith(('approve','reject','recheck')):
        i=batch.items.filter(pk=target).first()
        if not i:raise PermissionDenied
        if action.startswith('recheck'):return recheck(batch,i,page,action[-1],user_id,message_id,root)
        if i.status!='pending':raise PermissionDenied
        rejecting=action.startswith('reject')
        n,_=decide(batch.pk,item_pk=i.pk,telegram_id=user_id,reject=rejecting)
        notice='پیشنهاد رد شد. قیمت فروش تغییر نکرد.' if rejecting else 'قیمت پیشنهادی تأیید شد.'
        if not n:notice='این پیشنهاد قبلاً بررسی شده یا دیگر معتبر نیست.'
        return {**detail_card(batch,i.pk,page,action[-1]!='a',notice=notice),'decision_notice':notice}
    if action=='home':return digest(batch)
    return index(batch,page,action=='pending')  # includes legacy 'page'
