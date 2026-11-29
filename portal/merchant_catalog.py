"""Current fixed sale and local inventory, shared by staff and private bot admins."""
from django.contrib import messages
from django.core import signing
from django.core.exceptions import PermissionDenied,ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404,redirect,render
from django.views.decorators.http import require_http_methods

from .models import Audit,Product,ProductInventory,ProductSaleOverride,SourceProduct
from .notice_topics import recipients
from .pack_basis import pack_input
from .price_sync import price_signature
from .pricing import BusinessError
from .review_queue import current_pack,toman_input
from .templatetags.ui import fa_number


@transaction.atomic
def merchant_edit(pk,field,*,raw=None,ticket=None,request=None,site=None,telegram_id=None):
    if field not in ('stock','sale'):raise PermissionDenied
    if request is None:
        if telegram_id not in recipients():raise PermissionDenied
        identity=['tg',telegram_id]
    else:
        if telegram_id is not None or not request.user.is_staff:raise PermissionDenied
        identity=['web',request.user.pk]
    saving=ticket is not None
    links=SourceProduct.objects.filter(product_id=pk)
    link=(links.select_for_update() if saving else links).first()
    p=get_object_or_404(Product.objects.select_for_update() if saving else Product.objects,pk=pk)
    if request:
        for obj in (p,link if field=='sale' else None):
            if obj is not None:
                a=site.get_model_admin(type(obj))
                if not a.has_change_permission(request,obj) or not a.get_queryset(request).filter(pk=obj.pk).exists():raise PermissionDenied
    store=getattr(p,'inventory',None)
    stock=store.remaining if store else None
    amount=current_pack(p)
    if field=='sale' and amount is None:raise BusinessError('فروش ثابت برای محصول تومانی است؛ برای قیمت ارزی از ویرایش ارز و مبلغ استفاده کنید.')
    out={'pk':pk,'name':p.name,'units':p.price_per,'sale':amount,'stock':stock,
         'field':field,'source_available':link.available if link and link.sync_enabled else None}
    old=stock if field=='stock' else amount
    if not saving and raw is None:return out
    salt='portal.catalog-controls'
    state=[identity,pk,field,stock if field=='stock' else [price_signature(p),None if not link else
           [link.pk,str(link.observed_at),link.review_status,link.proposed_price]]]
    if saving:
        try:
            checked=signing.loads(ticket,salt=salt,max_age=600)
            if checked['state']!=state:raise signing.BadSignature()
        except signing.BadSignature:raise BusinessError('وضعیت یا مهلت پیش‌نمایش تغییر کرده است؛ دوباره بررسی کنید.') from None
        value=checked['value']
    elif field=='stock':
        text=str(raw).strip()
        if text in ('نامحدود','unlimited'):value=None
        elif text in ('0','۰','٠'):value=0
        else:value=pack_input(text)
    else:
        try:value=toman_input(raw)
        except ValidationError as exc:raise BusinessError(exc.messages[0]) from None
    fmt=lambda n:'نامحدود' if n is None else fa_number(n)
    out.update(value=value,old_label=fmt(old),new_label=fmt(value))
    if not saving:
        out['ticket']=signing.dumps({'state':state,'value':value},salt=salt,compress=True)
        return out
    changed=(stock!=value) if field=='stock' else (p.fixed_sale!=value)
    if changed:
        if field=='stock':
            if value is None:ProductInventory.objects.filter(product_id=p.pk).delete()
            else:ProductInventory.objects.update_or_create(product_id=p.pk,defaults={'remaining':value})
        else:
            ProductSaleOverride.objects.update_or_create(product_id=p.pk,defaults={'amount':value,'units':p.price_per})
            if link and link.review_status in ('pending','unchanged'):
                link.review_status='conflict';link.proposed_price=None;link.save(update_fields=['review_status','proposed_price'])
        Audit.objects.create(actor=request.user if request else None,action='product.stock.change' if field=='stock' else 'product.sale.fixed',
                             object_ref=str(pk),details={'old':old,'new':value,'units':p.price_per,'telegram_admin_id':telegram_id})
    return out


@require_http_methods(['GET','POST'])
def product_controls(request,site,pk,field):
    kwargs={'request':request,'site':site};preview=error=None
    try:
        if request.method=='POST' and request.POST.get('do')=='save':
            merchant_edit(pk,field,ticket=request.POST.get('ticket',''),**kwargs)
            messages.success(request,'تغییر برای همین محصول ثبت شد.');return redirect('admin:product_controls',pk,field)
        if request.method=='POST':preview=merchant_edit(pk,field,raw=request.POST.get('value',''),**kwargs)
        current=preview or merchant_edit(pk,field,**kwargs)
    except BusinessError as exc:
        error=str(exc)
        try:current=merchant_edit(pk,field,**kwargs)
        except BusinessError:current=None
    return render(request,'admin/portal/product_controls.html',{**site.each_context(request),'title':'موجودی محصول' if field=='stock' else 'قیمت فروش ثابت',
                  'p':current,'field':field,'preview':preview,'error':error,'pk':pk})
