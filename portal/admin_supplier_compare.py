"""Staff comparison desk. Pair edits touch evidence only, never a merchant SKU."""
from django.contrib import messages
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import IntegrityError,transaction
from django.http import Http404
from django.shortcuts import get_object_or_404,redirect,render
from django.views.decorators.http import require_GET,require_http_methods

from .models import Audit,Product,SourceProduct,SupplierCatalogSnapshot,SupplierPlanPair
from .pack_basis import pack_input
from .pricing import BusinessError
from .review_queue import allowed,current_pack
from .store_catalog import search_text
from .supplier_compare import OTHER,SOURCES,QuoteBook,key_filter,pair_for


def visible(request,site,links,write=False):
    """Respect both ModelAdmin queryset scopes and object permissions on both sides."""
    if not allowed(request,site,write):return {}
    sa,pa=(site.get_model_admin(model) for model in (SourceProduct,Product))
    links=list(links)
    ids=set(sa.get_queryset(request).filter(pk__in=[l.pk for l in links]).values_list('pk',flat=True))
    products=pa.get_queryset(request).in_bulk([l.product_id for l in links])
    def permit(admin,obj):
        return (admin.has_change_permission if write else admin.has_view_or_change_permission)(request,obj)
    return {(l.source,l.external_id):products[l.product_id] for l in links
            if l.pk in ids and l.product_id in products and permit(sa,l) and permit(pa,products[l.product_id])}


def panel_data(request,site,link):
    key=link.source,link.external_id
    book=QuoteBook();book.links[key]=link;pair=pair_for(key)
    if pair:
        book.load([pair.key(OTHER[link.source])])
        if len(visible(request,site,book.links.values()))!=len(book.links):
            return {'offers':[book.offer(key)],'summary':'مقایسهٔ این پلن در دسترس نیست.'}
        return book.comparison(pair,link.source)
    return {'offers':[book.offer(key)],'summary':'برای این پلن، منبع دوم تأیید نشده است.'}


@require_GET
def index(request,site):
    if not allowed(request,site):raise PermissionDenied
    book=QuoteBook();pairs=list(SupplierPlanPair.objects.order_by('premstore_name','pk'))
    known={p.key(s) for p in pairs for s in SOURCES}
    # Surface new same-title candidates after an ordinary scan without creating
    # any relationship. Ambiguous, already-linked and unmapped-on-both pairs
    # aren't actionable suggestions here.
    titles={}
    for s,feed in book.feeds.items():
        for k,row in feed.entries.items():
            if (s,k) not in known and (title:=search_text(row[0])):
                titles.setdefault(title,{}).setdefault(s,[]).append((s,k))
    hints=[tuple(sides[s][0] for s in SOURCES) for sides in titles.values()
           if all(len(sides.get(s,()))==1 for s in SOURCES)]
    book.load(known|{key for hint in hints for key in hint})
    products=visible(request,site,book.links.values())
    pairs=[p for p in pairs if all(p.key(s) not in book.links or p.key(s) in products for s in SOURCES)]
    page=Paginator(pairs,12).get_page(request.GET.get('page'));cards=[]
    for pair in page:
        c=book.comparison(pair)
        for o in c['offers']:o['product']=products.get((o['source'],o['id']))
        cards.append(c)
    suggestions=[]
    for keys in hints:
        if any(k in book.links and k not in products for k in keys):continue
        for i,k in enumerate(keys):
            if k in products:
                suggestions.append((products[k],keys[1-i][1]));break
    return render(request,'admin/portal/supplier_pairs.html',{**site.each_context(request),'title':'مقایسهٔ منابع',
                  'cards':cards,'page':page,'suggestions':suggestions})


def evidence_state(request,link,offers,pair):
    return [request.user.pk,link.product_id,link.pk,
            [[o[k] for k in ('source','id','name','present','feed_units','price','available','pack_override','maximum')] for o in offers],
            [pair.pk,pair.denapanel_name,pair.premstore_name,pair.bases] if pair else None]


SALT='portal.supplier-pair.v1'


@transaction.atomic
def update_pair(request,site,link,other_id):
    source=link.source;other=OTHER[source]
    keys=[(source,link.external_id),(other,other_id)]
    links=list(SourceProduct.objects.select_for_update().filter(key_filter(keys)).order_by('pk'))
    # Stabilize present/absent evidence for unmapped IDs too. Use the same
    # mappings-before-snapshot order as a complete scan.
    list(SupplierCatalogSnapshot.objects.select_for_update().filter(source__in=[source,other]).order_by('source').values_list('pk',flat=True))
    book=QuoteBook()
    book.links={(l.source,l.external_id):l for l in links}
    if not any(l.pk==link.pk and l.product_id==link.product_id for l in links):raise PermissionDenied
    if len(visible(request,site,links,True))!=len(links):raise PermissionDenied
    pair=SupplierPlanPair.objects.select_for_update().filter(**{source+'_id':link.external_id}).first()
    if pair and pair.key(other)!=keys[1]:raise BusinessError('ابتدا هم‌ارزی قبلی این پلن را بردارید.')
    if SupplierPlanPair.objects.filter(**{other+'_id':other_id}).exclude(pk=pair.pk if pair else None).exists():
        raise BusinessError('این شناسه با پلن دیگری مرتبط است. ابتدا همان تطبیق را بررسی کنید.')
    offers=[book.offer(key,pair) for key in keys]
    try:
        stamp=signing.loads(request.POST.get('stamp',''),salt=SALT,max_age=1800)
        if stamp!=evidence_state(request,link,offers,pair):raise signing.BadSignature()
    except signing.BadSignature:raise BusinessError('اطلاعات تطبیق تغییر کرده است؛ پیش‌نمایش را دوباره باز کنید.') from None
    action=request.POST.get('action')
    old=pair.bases if pair else None
    if action=='remove' and pair:
        pair.delete();bases=None
    elif action=='confirm':
        if any(not o['present'] or not o['name'] or o['legacy'] or o['failed'] or o['stale'] for o in offers):
            raise BusinessError('برای ثبت هم‌ارزی، عنوان و قیمت تازهٔ هر دو شناسه لازم است.')
        values={};bases={}
        for o in offers:
            s=o['source'];values.update({s+'_id':o['id'],s+'_name':o['name']})
            raw=request.POST.get('basis_'+s,'').strip()
            if raw or o['single']:
                bases[s]={'declared':o['feed_units'],'units':pack_input(raw) if raw else None,'one_only':o['single']}
        if pair:
            for k,v in values.items():setattr(pair,k,v)
            pair.bases=bases;pair.save()
        else:
            SupplierPlanPair.objects.create(**values,bases=bases)
    else:raise PermissionDenied
    Audit.objects.create(actor=request.user,action='source.pair.'+action,object_ref=str(link.product_id),
                         details={'offers':dict(keys),'previous_bases':old,'bases':bases})


@require_http_methods(['GET','POST'])
def details(request,site,pk):
    if not allowed(request,site):raise PermissionDenied
    link=get_object_or_404(SourceProduct,product_id=pk)
    key=link.source,link.external_id
    p=visible(request,site,[link]).get(key)
    if not p or link.source not in SOURCES:raise PermissionDenied
    source=link.source;other=OTHER[source]
    if request.method=='POST':
        other_id=request.POST.get('candidate','')
        if not 0<len(other_id)<=80 or not allowed(request,site,True):raise PermissionDenied
        try:update_pair(request,site,link,other_id)
        except IntegrityError:messages.error(request,'این تطبیق هم‌زمان تغییر کرده است؛ دوباره بررسی کنید.')
        except BusinessError as exc:messages.error(request,str(exc))
        else:messages.success(request,'مقایسهٔ منابع به‌روز شد.')
        return redirect('admin:supplier_comparison',pk)
    book=QuoteBook();book.links[key]=link;pair=pair_for(key)
    candidate=request.GET.get('candidate','')[:80]
    if pair:candidate=pair.key(other)[1]
    feed=book.feeds.get(other)
    if candidate and not pair and (not feed or candidate not in feed.entries):raise Http404
    own=book.offer(key,pair)
    summary={'offers':[own],'summary':'برای این پلن، منبع دوم تأیید نشده است.'}
    stamp=None;candidates=None
    query=request.GET.get('q','')[:120]
    if candidate:
        second=(other,candidate);book.load([second])
        if len(visible(request,site,book.links.values()))!=len(book.links):raise PermissionDenied
        if pair:summary=book.comparison(pair,source)
        else:summary={'offers':[own,book.offer(second)],'summary':'پیشنهاد تطبیق؛ هم‌ارزی این دو پلن هنوز تأیید نشده است.'}
        write=len(visible(request,site,book.links.values(),True))==len(book.links)
        if write:stamp=signing.dumps(evidence_state(request,link,summary['offers'],pair),salt=SALT,compress=True)
    elif feed:
        # Normalization only helps discovery. Even identical titles are never an automatic join.
        terms=search_text(query).split();title=search_text(own['name'] or p.name)
        def relevant(k,v):
            text=search_text(v[0])
            return ((query and (search_text(k)==search_text(query) or terms and all(t in text for t in terms)))
                    or ('q' in request.GET and not query) or (title and text==title))
        found=sorted([(k,v) for k,v in feed.entries.items() if relevant(k,v)],key=lambda x:(x[1][0],x[0]))
        candidates=Paginator(found,12).get_page(request.GET.get('page'))
    approved=Audit.objects.filter(action='source.price.apply',object_ref=str(pk)).order_by('-pk').first()
    return render(request,'admin/portal/supplier_comparison.html',{**site.each_context(request),'title':'منبع و مقایسهٔ قیمت',
                  'p':p,'link':link,'other':SOURCES[other],'summary':summary,'source':SOURCES[source],'pair':pair,
                  'candidate':candidate,'stamp':stamp,'page':candidates,'query':query,'sale':current_pack(p),
                  'approved':approved,'approved_source':SOURCES.get(approved.details.get('source')) if approved else None})
