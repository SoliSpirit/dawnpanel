"""A copy edit must never save a stale product price or flip a channel flag."""
from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404,redirect,render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from .models import Audit,Post,Product,ProductPageCopy


class PlanCopyForm(forms.ModelForm):
    description=forms.CharField(label='توضیح جداگانه برای جست‌وجو',max_length=160,required=False,
        widget=forms.Textarea(attrs={'rows':2}),
        help_text='اختیاری؛ اگر خالی باشد، معرفی همین پلن در جست‌وجو و پیش‌نمایش لینک نمایش داده می‌شود.')
    class Meta:
        model=ProductPageCopy
        fields=('heading','intro','description','buying_note','guide')
        widgets={'intro':forms.Textarea(attrs={'rows':2}),'buying_note':forms.Textarea(attrs={'rows':3})}
        help_texts={'heading':'نام سرویس و تفاوت این پلن را بنویسید. نام فروشگاه خودکار افزوده می‌شود؛ نشانی محصول تغییر نمی‌کند.',
                    'intro':'مدت و روش تحویل اشتراک یا نوع خدمت را معرفی کنید. در معرفی، عنوان و نکته می‌توانید {min} برای حداقل سفارش و {pack} برای تعداد مبنای قیمت بنویسید.'}

    def __init__(self,*args,product,**kwargs):
        super().__init__(*args,**kwargs)
        self.initial['description']=product.seo_description
        self.fields['guide'].queryset=Post.objects.filter(published=True).order_by('title')


@require_http_methods(['GET','HEAD','POST'])
def edit_plan(request,admin_model,pk):
    with transaction.atomic():
        qs=admin_model.get_queryset(request)
        if request.method=='POST':
            # Lock only the legacy product row, not nullable sidecar joins.
            p=get_object_or_404(Product.objects.select_for_update().filter(pk__in=qs.order_by().values('pk')),pk=pk)
        else:p=get_object_or_404(qs,pk=pk)
        if not admin_model.has_change_permission(request,p):raise PermissionDenied
        copy=ProductPageCopy.objects.filter(product_id=p.pk).first() or ProductPageCopy(product=p)
        form=PlanCopyForm(request.POST if request.method=='POST' else None,instance=copy,product=p)
        if request.method=='POST' and form.is_valid():
            if form.has_changed():
                if 'description' in form.changed_data:
                    p.seo_description=form.cleaned_data['description']
                    p.save(update_fields=['seo_description'])
                if set(form.changed_data)-{'description'}:form.save()
                Audit.objects.create(actor=request.user,action='product.page_copy',object_ref=str(pk),
                                     details={'fields':form.changed_data})
                admin_model.log_change(request,p,[{'changed':{'fields':[form.fields[k].label for k in form.changed_data]}}])
            messages.success(request,'تنظیمات صفحهٔ محصول ذخیره شد.')
            return redirect(reverse('admin:product_page_copy',args=[pk]))
    return render(request,'admin/portal/product/page_copy.html',{
        **admin_model.admin_site.each_context(request),'title':'ویرایش صفحهٔ محصول',
        'opts':Product._meta,'product':p,'form':form})
