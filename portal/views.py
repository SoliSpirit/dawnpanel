import secrets,uuid
from collections import Counter
from datetime import timedelta
from django.utils.encoding import iri_to_uri
from django.utils.http import url_has_allowed_host_and_scheme
from django.urls import reverse
from django.conf import settings
from django.shortcuts import render,redirect,get_object_or_404
from django.http import Http404,HttpResponse,HttpResponseForbidden,JsonResponse
from django.contrib.auth import login,logout
from django.contrib.auth.decorators import login_required,permission_required
from django.contrib import messages
from django.core.paginator import InvalidPage,Paginator
from django.db.models import F,Q,Sum
from django.db import transaction
from django.views.decorators.http import require_POST,require_GET,require_http_methods
from django.views.decorators.debug import sensitive_post_parameters,sensitive_variables
from django.views.decorators.cache import never_cache
from django.utils import timezone
from .models import *
from .forms import *
from .services import *
from .publication import published_products
from .store_catalog import families, category_tiles, filter_families, by_purchases, home_features, related_families, TAXONOMY, MESSAGING
from .catalog_pages import SECTION_COPY, section_url
from .messenger_kinds import KINDS
from .product_seo import plan_page
from .templatetags.storefront import family_cover
from .site_issues import report_dependency

ORDER_DRAFT_AGE = timedelta(minutes=20)
REGISTRATION_AGE = timedelta(minutes=15)

@never_cache
def removed_page(request):
    return render(request,'410.html',{'title':'این صفحه حذف شده است.','private_page':True},status=410)


def local_return_path(value):
    # Only local navigation; never use an arbitrary URL as a login redirect.
    if (isinstance(value,str) and len(value)<=1500 and value.startswith('/')
            and not value.startswith('//') and '\\' not in value
            and url_has_allowed_host_and_scheme(value,allowed_hosts=set())):
        return value
    return ''

def home(request):
    items=families()
    picks,bestsellers=home_features(items)
    return render(request,'home.html',{'families':picks,'bestsellers':bestsellers,
        'categories':category_tiles(items),'posts':Post.objects.filter(published=True).order_by('-first_published_at','-pk')[:3],
        'title':'دان‌پنل (DawnPanel) | خرید اشتراک هوش مصنوعی و خدمات دیجیتال',
        'description':'دان‌پنل (DawnPanel)، فروشگاه اشتراک ChatGPT، ابزارهای هوش مصنوعی، موسیقی و طراحی و خدمات روبیکا، ایتا و بله؛ مقایسهٔ پلن‌ها، قیمت مشخص و پیگیری سفارش.',
        'google_verification':settings.GOOGLE_SITE_VERIFICATION})

@require_GET
def contact(request):
    return render(request,'contact.html',{'title':'ارتباط با ما | پشتیبانی دان‌پنل',
        'description':'راه‌های ارتباط با دان‌پنل: تماس تلفنی، ایمیل، گفتگوی آنلاین و پیگیری سفارش با تیکت.',
        'contact_phone':settings.CONTACT_PHONE,'contact_tel':'+98'+settings.CONTACT_PHONE.removeprefix('0'),
        'contact_email':settings.CONTACT_EMAIL})

def ai_catalog(request):
    return catalog(request,section_key='ai')

@require_http_methods(['GET','HEAD'])
def catalog_section(request,section_key):
    if section_key not in SECTION_COPY: raise Http404
    if section_key=='ai':
        return redirect(reverse('ai_catalog',query=request.GET),permanent=True)
    return catalog(request,section_key=section_key)

def _public_page(request,items,size):
    numbers=request.GET.getlist('page')
    if numbers and (len(numbers)!=1 or not numbers[0].isdecimal()):raise Http404
    try:return Paginator(items,size).page(numbers[0] if numbers else 1)
    except InvalidPage:raise Http404 from None

@require_http_methods(['GET','HEAD'])
def catalog(request,section_key=None):
    if not section_key and (request.GET.get('platform')=='telegram' or request.GET.get('section')=='telegram'):
        return redirect(reverse('catalog')+'?collection=messaging')
    old_section=request.GET.get('section','')
    if not section_key and old_section in SECTION_COPY and set(request.GET)<= {'section','page'}:
        params=request.GET.copy();del params['section']
        return redirect(section_url(old_section)+('?' + params.urlencode() if params else ''),permanent=True)
    items=families()
    platform='' if section_key else request.GET.get('platform','')
    if platform not in ['rubika','eitaa','bale','ai','telegram','other']: platform=''
    section=section_key or old_section
    if section not in {row[0] for row in TAXONOMY}: section=''
    collection=request.GET.get('collection','')
    if collection not in {'subscriptions','messaging'} or section or platform: collection=''
    category=request.GET.get('category','')
    q=request.GET.get('q','')[:100].strip()
    scope=filter_families(items,section=section,platform=platform,collection=collection)
    # Continue resolving old numeric bookmarks against their original SKU sets.
    # In new menus only subscriptions use those IDs; messenger choices are order types.
    subscription_ids=set();service_ids=set()
    for f in scope:
        ids=subscription_ids if f.subscription else service_ids
        ids.update(str(p.category_id) for p in f.search_plans if not platform or p.platform==platform)
    kind=category if category in KINDS else ''
    if not kind and category not in subscription_ids and category not in service_ids:category=''
    messaging_nav=(section or platform) in MESSAGING or collection=='messaging'
    searched=filter_families(scope,platform=platform,query=q) if q else scope
    if kind:filtered=[f for f in searched if f.service_kind==kind]
    elif category:filtered=filter_families(searched,platform=platform,category=category,query=q)
    else:filtered=list(searched)
    kinds_present={f.service_kind for f in scope if f.service_kind}
    kind_counts=Counter(f.service_kind for f in searched if f.service_kind)
    kind_options=[{'key':k,'label':v,'count':kind_counts[k]} for k,v in KINDS.items() if k in kinds_present or k==kind]
    sort=request.GET.get('sort','')
    if sort not in {'price','-price'}: sort=''
    if sort in {'price','-price'}:
        filtered.sort(key=lambda f:(f.minimum is None, (f.minimum or 0)*(-1 if sort=='-price' else 1)))
    else:
        filtered=by_purchases(filtered)
    label=next((row[1] for row in TAXONOMY if row[0]==(section or platform)),
               {'subscriptions':'اشتراک‌ها و ابزارها','messaging':'خدمات پیام‌رسان‌ها'}.get(collection,'همه محصولات'))
    page=_public_page(request,filtered,12)
    heading,description=SECTION_COPY.get(section_key,('فروشگاه دان‌پنل','انتخاب اشتراک و خدمات دیجیتال بر اساس دسته‌بندی؛ مقایسه پلن‌ها و خرید از دان‌پنل.'))
    tiles=scope if collection else items
    if messaging_nav:
        tiles=[f for f in items if f.section in MESSAGING]
        if not section_key:heading=label
    return render(request,'catalog.html',{'page':page,'platform':platform,'q':q,'category':category,
        'section':section,'sort':sort,'categories':category_tiles(tiles),'section_label':label,
        'collection':collection,'collection_tab':collection or ('messaging' if (section or platform) in MESSAGING else 'subscriptions' if section or platform else ''),
        'messaging_nav':messaging_nav,'kind_options':kind_options,'kind_label':KINDS.get(kind,''),
        'service_count':sum(kind_counts.values()),'legacy_category':category in service_ids and category not in subscription_ids,
        'catalog_categories':Category.objects.filter(pk__in=subscription_ids),
        'landing':section_key,'catalog_heading':heading,'landing_empty':bool(section_key and not scope),
        'catalog_path':section_url(section) if section in SECTION_COPY else reverse('catalog'),
        'title':(heading if section_key else label)+' | فروشگاه دان‌پنل','description':description})

def _purchase_prices(p):
    pricing=minimum=listed_total=None
    try:
        pricing=pricing_for(p)
        if p.sold_out:
            # Display only, never use a stock-free quote to create a checkout.
            from dataclasses import replace
            listed_total=replace(pricing,stock=None).quote(p.min_order).total
        else:
            minimum=pricing.quote(p.min_order);listed_total=minimum.total
    except BusinessError: pass
    return pricing,minimum,listed_total


@require_http_methods(['GET','HEAD'])
def family_plans(request,pk):
    from .plan_picker import comparison_context
    items=families()
    family=next((f for f in items if any(p.pk==pk for p in f.search_plans)),None)
    if not family:raise Http404
    if len(family.plans)==1:return redirect(family.first)
    choice=request.GET.getlist('plan')
    if choice:
        p=next((plan for plan in family.plans if choice==[str(plan.pk)]),None)
        if p is None:raise Http404
    else:
        p=family.first
    if request.path!=family.plans_url:
        return redirect(family.plans_url+(f'?plan={p.pk}' if choice else ''))
    pricing,quote,listed_total=_purchase_prices(p)
    form=OrderForm(initial={'quantity':p.min_order},product=p,collect_target=request.user.is_authenticated,
                   stock=pricing.stock if pricing else None)
    return render(request,'family_plans.html',{
        **comparison_context(family,p),'family_picker':True,'family':family,'selected':p,
        'orderable_count':sum(plan.catalog_price is not None for plan in family.plans),
        'family_art':family_cover(family),'related':related_families(items,family),
        'form':form,'pricing':pricing,'quote':quote,'display_total':quote.total if quote else None,
        'listed_total':listed_total,'sold_out':p.sold_out,'orderable':quote is not None,
        'purchase_heading':f'خرید {"اشتراک" if family.subscription else "خدمات"} {family.name}',
        'title':f'خرید {"اشتراک" if family.subscription else "خدمات"} {family.name} | قیمت و مقایسه پلن‌ها | دان‌پنل',
        'description':f'قیمت، شرایط و موجودی همهٔ پلن‌های {family.name} را مقایسه کنید و پلن دلخواهتان را برای سفارش انتخاب کنید.'})


@require_http_methods(['GET','HEAD','POST'])
@sensitive_post_parameters('target','edit_checkout')
def product(request,pk,slug=None):
    items=families()
    family,p=next(((f,plan) for f in items for plan in f.plans
                   if plan.pk==pk or any(alias.pk==pk for alias in plan.web_aliases)),(None,None))
    if p is None: raise Http404
    if request.method in ('GET','HEAD') and p.pk!=pk:
        return redirect(p)  # A preference between eligible SKUs is not permanent.
    if request.method in ('GET','HEAD') and iri_to_uri(request.path)!=p.get_absolute_url():
        return redirect(p,permanent=True)
    draft=request.session.get('order_draft')
    initial={'quantity':p.min_order}
    restored=False
    editing=request.method=='POST' and 'edit_checkout' in request.POST
    if editing:
        # Only the current, explicitly reopened review can restore a delivery
        # target. Its old confirmation must not remain payable after that.
        pending=request.session.get('checkout')
        if (not request.user.is_authenticated or not pending or pending['product_id']!=p.pk
                or not secrets.compare_digest(request.POST['edit_checkout'].encode(),pending['key'].encode())):
            messages.info(request,'این مرور سفارش دیگر باز نیست. انتخاب فعلی را بررسی کنید.')
            return redirect(p)
        initial.update(quantity=pending['quantity'],target=pending['target'])
        request.session.pop('checkout')
    if draft:
        if timezone.now().timestamp()-draft['at']>ORDER_DRAFT_AGE.total_seconds():
            request.session.pop('order_draft',None)
        elif (not p.sold_out and request.method=='GET' and request.user.is_authenticated and
              draft['product_id'] in {p.pk, *(alias.pk for alias in p.web_aliases)}):
            initial['quantity']=draft['quantity']
            restored=True
    pricing,minimum,listed_total=_purchase_prices(p)
    quote=minimum
    adjusted=False
    if (restored or editing) and minimum is not None:
        try:quote=pricing.quote(initial['quantity'])
        except BusinessError:
            initial['quantity']=p.min_order
            adjusted=True
            if restored:request.session.pop('order_draft',None)
    submitting=request.method=='POST' and not editing and not p.sold_out
    form=OrderForm(request.POST if submitting else None,initial=initial,product=p,
                   collect_target=request.user.is_authenticated,stock=pricing.stock if pricing else None)
    if submitting:
        form.is_valid()
        quantity=form.cleaned_data.get('quantity')
        quote=None
        if quantity is not None and pricing:
            try:quote=pricing.quote(quantity)
            except BusinessError as e:form.add_error('quantity',str(e))
        elif not pricing:form.add_error(None,'قیمت محصول نیاز به بررسی دارد.')
        if quote is not None and not form.errors:
            if not request.user.is_authenticated:
                # Keep the selected plan and quantity, not the guest's delivery data.
                request.session['order_draft']={'product_id':p.pk,'quantity':quantity,
                                               'at':timezone.now().timestamp()}
                request.session['login_return']=p.get_absolute_url()
                return redirect('login')
            request.session.pop('order_draft',None)
            key=str(uuid.uuid4())
            pending={'product_id':p.pk,'quantity':quantity,'target':form.cleaned_data['target'],
                     'quoted_total':quote.total,'quoted_breakdown':quote.breakdown,'key':key}
            request.session['checkout']=pending
            response=render(request,'review.html',{'product':p,'pending':pending,'total':quote.total,'quote':quote,'title':'تایید سفارش','private_page':True})
            response['Cache-Control']='private, no-store'
            return response
    private=restored or request.method=='POST'
    page_copy=plan_page(p,family)
    response=render(request,'product.html',{'product':p,'family':family,
        'related':related_families(items,family),
        'form':form,'pricing':pricing,'quote':quote,'display_total':quote.total if quote else None,'restored':restored,
        'orderable':minimum is not None,'editing':editing,'adjusted':adjusted,'private_page':private,
        'sold_out':p.sold_out,'listed_total':listed_total,
        'plan_page':page_copy,'plan_art':family_cover(family,p),'title':page_copy['title'],'description':page_copy['description']})
    if private: response['Cache-Control']='private, no-store'
    return response


@require_http_methods(['GET','HEAD'])
def product_cover(request,pk):
    from .product_art import artwork_key, gallery_jpeg
    product=get_object_or_404(published_products().only('name','platform'),pk=pk)
    response=HttpResponse(gallery_jpeg(artwork_key(pk,product.platform,product.name)),content_type='image/jpeg')
    response['Cache-Control']='public, max-age=300'
    return response

@require_POST
@login_required
def checkout(request):
    pending=request.session.get('checkout')
    expected=pending.get('key') if pending else None
    if not expected or not secrets.compare_digest(request.POST.get('key','').encode(),expected.encode()):
        messages.error(request,'درخواست منقضی شده است. سفارش را دوباره بررسی کنید.');return redirect('catalog')
    try:
        order=place_order(request.user.account,**pending)
        request.session.pop('checkout',None)
        messages.success(request,'سفارش ثبت شد. کد پیگیری: '+order.tracking_code)
        return redirect('order',pk=order.pk)
    except (BusinessError,Account.DoesNotExist) as e:
        request.session.pop('checkout',None)
        messages.error(request,str(e));return redirect('product',pk=pending['product_id'])

@never_cache
@require_http_methods(['GET','HEAD','POST'])
def sign_in(request):
    destination=local_return_path(request.GET.get('next'))
    if request.user.is_authenticated: return redirect(destination or 'dashboard')
    if destination: request.session['login_return']=destination
    if request.method in ('GET','HEAD') and pending_registration(request) and request.GET.get('change')!='1':
        return redirect('register')
    if not request.session.session_key: request.session.create()
    form=PhoneForm(request.POST or None)
    if request.method=='POST' and form.is_valid():
        try:
            otp=request_otp(form.cleaned_data['phone'],request.session.session_key,request.META.get('REMOTE_ADDR',''))
            request.session.pop('registration',None)
            request.session['otp_id']=str(otp.pk);request.session['otp_phone']=otp.phone
            return redirect('verify')
        except BusinessError as e:
            report_dependency(request,e);form.add_error(None,str(e))
    return render(request,'auth.html',{'form':form,'title':'ورود یا ثبت‌نام','subtitle':'کد ورود را برایتان پیامک می‌کنیم. برای حساب جدید، بعد از تأیید شماره، نام، نام خانوادگی، کد ملی و تاریخ تولد شمسی را وارد کنید.','button':'دریافت کد ورود',
        'returning_to_order':bool(request.session.get('order_draft'))})

@require_GET
def campaign(request,code):
    link=get_object_or_404(Campaign,code=code,active=True)
    Campaign.objects.filter(pk=link.pk).update(clicks=F('clicks')+1)
    request.session['campaign']={'id':link.pk,'at':int(timezone.now().timestamp())}
    response=redirect('catalog')
    response['Cache-Control']='private, no-store'
    response['X-Robots-Tag']='noindex, nofollow'
    return response

def pending_registration(request):
    grant=request.session.get('registration')
    if grant and 0<=timezone.now().timestamp()-grant['at']<REGISTRATION_AGE.total_seconds():return grant
    request.session.pop('registration',None)


@sensitive_variables()
def finish_login(request,phone,*,identity=None):
    attribution=request.session.get('campaign')
    campaign_id=attribution['id'] if attribution and 0<=timezone.now().timestamp()-attribution['at']<=30*86400 else None
    user=login_account(phone,campaign_id=campaign_id,identity=identity)
    login(request,user,backend='django.contrib.auth.backends.ModelBackend')
    Audit.objects.create(actor=user,action='account.login')
    request.session.pop('registration',None);request.session.pop('campaign',None)
    # Keep a fixed deadline even when checkout or chat updates the session.
    request.session.set_expiry(timezone.now()+timedelta(seconds=settings.SESSION_COOKIE_AGE))
    destination=local_return_path(request.session.pop('login_return',''))
    return redirect(destination or ('staff' if user.is_staff else 'dashboard'))


@never_cache
@sensitive_post_parameters('code')
@require_http_methods(['GET','HEAD','POST'])
def verify(request):
    if request.user.is_authenticated: return redirect('dashboard')
    otp_id=request.session.get('otp_id')
    if not otp_id: return redirect('register' if pending_registration(request) else 'login')
    form=CodeForm(request.POST or None)
    if request.method=='POST' and form.is_valid():
        code=form.cleaned_data['code']
        if not rate_limit('verify-ip:'+request.META.get('REMOTE_ADDR',''),30,900): form.add_error(None,'تعداد تلاش‌ها بیش از حد مجاز است.')
        else:
            phone=verify_otp(otp_id,code,request.session.session_key)
            if phone:
                request.session.pop('otp_id',None);request.session.pop('otp_phone',None)
                try:return finish_login(request,phone)
                except RegistrationRequired:
                    request.session.cycle_key()
                    request.session['registration']={'phone':phone,'at':timezone.now().timestamp(),'key':secrets.token_urlsafe(24)}
                    return redirect('register')
                except BusinessError as e: form.add_error(None,str(e))
            else: form.add_error(None,'کد اشتباه، منقضی یا مصرف شده است. پس از پنج تلاش، کد جدید بگیرید.')
    return render(request,'auth.html',{'form':form,'title':'تایید شماره موبایل','subtitle':'کد پیامک‌شده را وارد کنید. اعتبار کد پنج دقیقه است.','button':'تایید و ورود','verify':True,
        'returning_to_order':bool(request.session.get('order_draft'))})


@never_cache
@sensitive_post_parameters()
@require_http_methods(['GET','HEAD','POST'])
def register(request):
    from .profile import RegistrationForm
    if request.user.is_authenticated:return redirect('profile')
    grant=pending_registration(request)
    if not grant:
        messages.info(request,'برای ثبت‌نام، ابتدا شمارهٔ موبایل خود را تأیید کنید.')
        return redirect('login')
    if request.method=='POST' and not secrets.compare_digest(request.POST.get('registration_key','').encode(),grant['key'].encode()):
        messages.info(request,'فرم ثبت‌نام تغییر کرده است. شماره و مشخصات را دوباره بررسی کنید.')
        return redirect('register')
    form=RegistrationForm(request.POST if request.method=='POST' else None)
    if request.method=='POST' and form.is_valid():
        try:return finish_login(request,grant['phone'],identity=form.cleaned_data)
        except BusinessError as e:
            request.session.pop('registration',None);messages.error(request,str(e))
            return redirect('login')
    return render(request,'auth.html',{'form':form,'title':'تکمیل ثبت‌نام','subtitle':'برای ساخت پروفایل، هر چهار مورد را تکمیل کنید.',
        'button':'ثبت‌نام و ادامه','registering':True,'registration_key':grant['key'],'phone_suffix':grant['phone'][-4:],
        'returning_to_order':bool(request.session.get('order_draft')),'private_page':True})


@require_POST
def sign_out(request):
    if request.user.is_authenticated:Audit.objects.create(actor=request.user,action='account.logout')
    logout(request)
    return redirect('home')

@login_required
def dashboard(request):
    a=request.user.account;wallet=get_object_or_404(LegacyUser,pk=a.legacy_id)
    orders=Order.objects.filter(user_id=a.legacy_id)
    return render(request,'dashboard.html',{'wallet':wallet,'orders':orders[:5],'transactions':Ledger.objects.filter(user_id=a.legacy_id)[:6],'order_count':orders.count(),'pending_count':orders.filter(status__in=['pending','confirmed','approved','processing']).count(),'ticket_count':Ticket.objects.filter(user=request.user).exclude(status='closed').count(),'rank':MemberRank.objects.filter(min_spending__lte=wallet.total_purchases).last(),'title':'حساب کاربری'})

@login_required
@sensitive_post_parameters()
@require_http_methods(['GET','POST'])
def profile(request):
    from .profile import ProfileForm,encrypt_national_code
    import jdatetime
    account=request.user.account
    initial={name:getattr(request.user,name) for name in ['first_name','last_name','email']}
    if initial['first_name']=='کاربر دان پنل':initial['first_name']=''
    initial.update({'province':account.province,'city':account.city,'birth_date':jdatetime.date.fromgregorian(date=account.birth_date).strftime('%Y/%m/%d') if account.birth_date else ''})
    form=ProfileForm(request.POST if request.method=='POST' else None,initial=initial)
    if request.method=='POST' and form.is_valid():
        with transaction.atomic():
            account=Account.objects.select_for_update().get(user=request.user)
            for field in ['first_name','last_name','email']:setattr(request.user,field,form.cleaned_data[field])
            request.user.save(update_fields=['first_name','last_name','email'])
            for field in ['birth_date','province','city']:setattr(account,field,form.cleaned_data[field])
            if form.cleaned_data['clear_national_code']:account.national_code_encrypted=''
            elif form.cleaned_data['national_code']:account.national_code_encrypted=encrypt_national_code(form.cleaned_data['national_code'])
            account.save(update_fields=['national_code_encrypted','birth_date','province','city'])
            name=request.user.get_full_name().strip()
            LegacyUser.objects.filter(pk=account.legacy_id).update(full_name=name[:255] or 'کاربر سایت')
            Audit.objects.create(actor=request.user,action='profile.update',object_ref=str(account.pk),details={'fields':form.changed_data})
        messages.success(request,'اطلاعات پروفایل ذخیره شد.')
        return redirect('profile')
    return render(request,'profile.html',{'form':form,'has_national_code':bool(account.national_code_encrypted),'title':'اطلاعات پروفایل | دان‌پنل'})

@login_required
def orders(request):
    rows=Order.objects.filter(user_id=request.user.account.legacy_id)
    return render(request,'orders.html',{'page':Paginator(rows,20).get_page(request.GET.get('page')),'title':'سفارش‌های من'})

@login_required
def order_detail(request,pk):
    order=get_object_or_404(Order.objects.select_related('amounts'),pk=pk,user_id=request.user.account.legacy_id)
    return render(request,'order.html',{'order':order,'title':'سفارش '+order.tracking_code})

@login_required
def charge(request):
    from .crypto_topups import available_rates,method_open
    from .exchange_rates import currency_rates,RateError
    form=ChargeForm(request.POST or None)
    if request.method=='POST' and form.is_valid():
        try:
            if not rate_limit('payment:'+str(request.user.pk),5,300): raise BusinessError('کمی بعد دوباره تلاش کنید.')
            return redirect(start_payment(request.user.account,form.cleaned_data['amount']))
        except BusinessError as e:
            report_dependency(request,e);form.add_error(None,str(e))
    star=Currency.objects.filter(code='STAR',type='telegram',is_active=True).select_related('fx').first()
    try:star_buy=currency_rates(star).buy if star and method_open('stars') else None
    except RateError:star_buy=None
    crypto=method_open('crypto')
    return render(request,'charge.html',{'form':form,'title':'شارژ کیف پول','crypto_open':crypto,'has_crypto_rate':crypto and bool(available_rates()),'star_buy':star_buy})

@require_GET
def payment_callback(request):
    amount=None;ref=None;error=None
    try:
        if request.GET.get('Status')!='OK': raise BusinessError('پرداخت لغو شده است یا هنوز تایید نشده است.')
        amount,ref=verify_payment(request.GET.get('Authority'))
    except BusinessError as e:
        report_dependency(request,e);error=str(e)
    return render(request,'payment.html',{'amount':amount,'ref':ref,'error':error,'title':'نتیجه پرداخت'})

@login_required
def tickets(request):
    form=TicketForm(request.POST or None)
    if request.method=='POST' and form.is_valid():
        if rate_limit('ticket:'+str(request.user.pk),5,3600):
            with transaction.atomic():
                ticket=form.save(commit=False);ticket.user=request.user;ticket.save()
                TicketMessage.objects.create(ticket=ticket,author=request.user,body=form.cleaned_data['body'])
            messages.success(request,'تیکت شما ثبت شد.');return redirect('ticket',pk=ticket.pk)
        form.add_error(None,'تعداد تیکت‌ها زیاد است. کمی بعد تلاش کنید.')
    return render(request,'tickets.html',{'tickets':Ticket.objects.filter(user=request.user)[:50],'form':form,'title':'پشتیبانی و تیکت‌ها'})

@login_required
def ticket_detail(request,pk,*,site=None):
    staff=request.user.is_staff and request.user.has_perm('portal.change_ticket')
    route='admin:desk_ticket' if site else 'ticket'
    rows=Ticket.objects.all() if staff else Ticket.objects.filter(user=request.user)
    ticket=get_object_or_404(rows,pk=pk)
    form=ReplyForm(request.POST or None)
    if request.method=='POST' and form.is_valid():
        if ticket.status=='closed': form.add_error(None,'این تیکت بسته شده است.')
        elif not rate_limit('reply:'+str(request.user.pk),30,300): form.add_error(None,'کمی بعد تلاش کنید.')
        else:
            with transaction.atomic():
                ticket=get_object_or_404(rows.select_for_update(),pk=pk)
                if ticket.status=='closed':
                    messages.error(request,'این تیکت بسته شده است.')
                    return redirect(route,pk=pk)
                TicketMessage.objects.create(ticket=ticket,author=request.user,body=form.cleaned_data['body'])
                ticket.status='answered' if staff else 'open';ticket.save()
                if staff: Audit.objects.create(actor=request.user,action='ticket.reply',object_ref=str(pk))
            return redirect(route,pk=pk)
    from .crypto_topups import can_settle,SettleForm,current_buy
    from .exchange_rates import RateError
    entry=getattr(ticket,'crypto_topup',None)
    settle_form=buy=None
    if entry and not entry.credited and ticket.status!='closed' and can_settle(request.user):
        try:
            buy=current_buy(entry.code)
            settle_form=SettleForm(initial={'units':format(entry.units.normalize(),'f'),'expected':buy})
        except RateError:pass
    return render(request,'admin/portal/desk_ticket.html' if site else 'ticket.html',{**(site.each_context(request) if site else {}),
        'close_route':'admin:desk_ticket_close' if site else 'close_ticket','settle_route':'admin:desk_ticket_settle' if site else 'settle_crypto',
        'ticket':ticket,'thread':ticket.messages.select_related('author'),'form':form,'title':ticket.subject,
        'staff_reply':staff,'topup':entry,'settle_form':settle_form,'settle_rate':buy})

@require_POST
@login_required
@transaction.atomic
def close_ticket(request,pk,*,return_route='ticket'):
    ticket=get_object_or_404(Ticket.objects.select_for_update(),pk=pk)
    if ticket.user_id!=request.user.pk and not (request.user.is_staff and request.user.has_perm('portal.change_ticket')): return HttpResponseForbidden()
    if ticket.status!='closed':
        ticket.status='closed';ticket.save()
        if request.user.is_staff and request.user.has_perm('portal.change_ticket'):
            Audit.objects.create(actor=request.user,action='ticket.close',object_ref=str(pk))
    return redirect(return_route,pk=pk)

@login_required
def staff(request):
    if not request.user.is_staff: return HttpResponseForbidden()
    if not any(request.user.has_perm('portal.'+p) for p in ['change_order','change_ticket']):
        return redirect('admin:chat_desk' if request.user.has_perm('portal.change_chatconversation') else 'admin:index')
    return redirect('admin:requests_desk')

@require_POST
@permission_required('portal.change_order',raise_exception=True)
def staff_order(request,pk):
    if not request.user.is_staff:return HttpResponseForbidden()
    try: change_order(request.user,pk,request.POST.get('status'),request.POST.get('note','')[:2000]);messages.success(request,'سفارش به‌روزرسانی شد.')
    except BusinessError as e: messages.error(request,str(e))
    return redirect('admin:requests_desk')

@require_http_methods(['GET','HEAD'])
def blog(request):
    page=_public_page(request,Post.objects.filter(published=True).order_by('-first_published_at','-pk'),9)
    return render(request,'blog.html',{'page':page,'title':'مجلهٔ دان‌پنل | راهنمای اشتراک‌ها و خدمات دیجیتال',
        'description':'راهنماهای دان‌پنل برای انتخاب و استفاده از اشتراک‌ها و خدمات دیجیتال، مدیریت حساب و پیگیری سفارش‌ها.'})

@require_http_methods(['GET','HEAD'])
def post(request,slug):
    p=get_object_or_404(Post,published=True,slug=slug)
    # Production collation accepts alternate spellings; only the stored local
    # permalink serves the article. Its editorial canonical is just metadata.
    if slug!=p.slug:
        return redirect(reverse('post',kwargs={'slug':p.slug},query=request.GET),permanent=True)
    response=render(request,'post.html',{'post':p,'title':p.title,'description':p.summary})
    if p.seo_noindex:response['X-Robots-Tag']='noindex, follow'
    return response

def legal(request,page):
    pages={'terms':('قوانین استفاده','پیش از سفارش، توضیحات، تعداد و مقصد را بررسی کنید. زمان انجام هر خدمت به شرایط همان محصول وابسته است. تضمینی درباره نتیجه تجاری یا رشد مخاطبان داده نمی‌شود. خدمات برای استفاده قانونی ارائه می‌شوند. در صورت لغو سفارش توسط پشتیبانی، وجه به کیف پول برمی‌گردد. برای اختلاف در پرداخت یا سفارش، از تیکت استفاده کنید.'),'privacy':('حریم خصوصی','شمارهٔ موبایل برای ورود و اتصال حساب استفاده می‌شود. برای ساخت حساب جدید در سایت، پس از تأیید شماره، نام، نام خانوادگی، کد ملی و تاریخ تولد شمسی را برای پروفایل شما می‌گیریم. ایمیل، استان و شهر اختیاری‌اند. کد ملی رمزگذاری می‌شود و در پروفایل نمایش داده نمی‌شود؛ بررسی قالب آن به معنی احراز هویت رسمی نیست. می‌توانید مشخصات خود را در پروفایل ویرایش و کد ملی را حذف کنید. اطلاعات سفارش و پرداخت برای ارائهٔ خدمات نگهداری می‌شوند. رمز یک‌بارمصرف سایت به‌صورت هش ذخیره می‌شود. دسترسی کارکنان براساس نقش محدود است. درخواست بررسی، اصلاح یا حذف اطلاعات را از طریق تیکت ثبت کنید.'),'about':('درباره دان پنل','دان پنل، فروشگاه اشتراک‌های هوش مصنوعی و خدمات روبیکا، ایتا و بله است. محصولات، موجودی و وضعیت سفارش‌ها در یک حساب مدیریت می‌شوند. پیش از ثبت سفارش، راهنمای محصول را بخوانید و در صورت نیاز با پشتیبانی تیکتی در ارتباط باشید.')}
    if page not in pages: return HttpResponse(status=404)
    title,body=pages[page];return render(request,'legal.html',{'title':title,'body':body})

def robots(request): return HttpResponse('User-agent: *\nDisallow: /admin\nDisallow: /manage/\nDisallow: /account/\nDisallow: /staff/\nDisallow: /login/\nDisallow: /logout/\nDisallow: /support/chat/\nDisallow: /payment/\nDisallow: /healthz/\nSitemap: https://dawnpanel.ir/sitemap.xml\n',content_type='text/plain')

def sitemap(request):
    from xml.sax.saxutils import escape
    from portal.templatetags.storefront import post_image
    from .journal_seo import post_seo
    items=families()
    entries=[(path,None,None) for path in ['/','/services/','/blog/','/contact/','/faq/','/about/','/terms/','/privacy/']]
    entries += [(section_url(key),None,None) for key in sorted({f.section for f in items} & SECTION_COPY.keys())]
    entries += [(f.plans_url,None,None) for f in items if len(f.plans)>1]
    entries += [(p.get_absolute_url(),None,family_cover(family,p)['image']) for family in items for p in family.plans]
    entries += [(p.get_absolute_url(),p.updated_at.date().isoformat(),post_image(p))
                for p in Post.objects.filter(published=True,seo_noindex=False) if not p.seo_canonical or post_seo(p)['self_canonical']]
    body=[]
    for path,modified,image in entries:
        entry='<url><loc>https://dawnpanel.ir'+escape(iri_to_uri(path))+'</loc>'
        if modified:entry+='<lastmod>'+modified+'</lastmod>'
        if image:entry+='<image:image><image:loc>https://dawnpanel.ir'+escape(image)+'</image:loc></image:image>'
        body.append(entry+'</url>')
    data='<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">'+''.join(body)+'</urlset>'
    return HttpResponse(data,content_type='application/xml')

def health(request):
    with connection.cursor() as c: c.execute('SELECT 1');c.fetchone()
    return JsonResponse({'status':'ok'})


@login_required
def gift(request):
    form=GiftForm(request.POST or None)
    if request.method=='POST' and form.is_valid():
        try:
            if not rate_limit('gift:'+str(request.user.pk),8,900): raise BusinessError('کمی بعد دوباره تلاش کنید.')
            amount=redeem_gift(request.user.account,form.cleaned_data['code'])
            messages.success(request,f'کد هدیه مصرف شد؛ {amount:,} تومان به کیف پول اضافه شد.')
            return redirect('dashboard')
        except BusinessError as e: form.add_error(None,str(e))
    return render(request,'simple_form.html',{'form':form,'title':'کد هدیه','subtitle':'کدهای هدیه ربات و سایت از یک موجودی استفاده می‌کنند.','button':'ثبت کد هدیه'})

@login_required
def referrals(request):
    wallet=LegacyUser.objects.get(pk=request.user.account.legacy_id)
    return render(request,'referrals.html',{'wallet':wallet,'title':'دعوت دوستان و پورسانت'})
