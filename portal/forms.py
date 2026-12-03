from django import forms
from django.utils.html import escape
from .models import Ticket
from .pricing import MAX_QUANTITY
from .storefront_copy import destination_guide
from .customer_copy import customer_text

PERSIAN_DIGITS = str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789')

class PhoneForm(forms.Form):
    phone=forms.CharField(label='شماره موبایل',max_length=20,widget=forms.TextInput(attrs={'inputmode':'tel','autocomplete':'tel','placeholder':'۰۹۱۲۱۲۳۴۵۶۷','dir':'ltr'}))
class CodeForm(forms.Form):
    code=forms.RegexField(r'^[0-9]{6}$',label='کد شش رقمی',widget=forms.TextInput(attrs={'inputmode':'numeric','autocomplete':'one-time-code','maxlength':6,'dir':'ltr'}))
    def __init__(self, data=None, *args, **kwargs):
        if data is not None and isinstance(data.get('code'), str):
            data=data.copy()
            data['code']=data['code'].translate(PERSIAN_DIGITS)
        super().__init__(data, *args, **kwargs)
class OrderForm(forms.Form):
    quantity=forms.IntegerField(label='تعداد',min_value=1,max_value=100000000)
    target=forms.CharField(label='لینک یا شناسه مقصد',max_length=1500,required=False,widget=forms.TextInput(attrs={'dir':'ltr','placeholder':'https://…'}))

    def __init__(self,*args,product,collect_target,stock=None,**kwargs):
        super().__init__(*args,**kwargs)
        quantity=self.fields['quantity']
        if product.min_order==product.max_order:
            quantity.widget=forms.HiddenInput()
        else:
            limit=min(product.max_order or MAX_QUANTITY,MAX_QUANTITY)
            quantity.widget.attrs.update(min=product.min_order,max=min(limit,stock) if stock is not None else limit)
        if not collect_target:
            del self.fields['target']
            return
        target=self.fields['target']
        target.required=product.need_link
        if product.platform in ('ai','other'):
            target.label='ایمیل یا توضیحات سفارش'
            target.widget.attrs.update(dir='auto',placeholder='ایمیل یا اطلاعات سفارش')
            target.help_text='اطلاعات لازم برای تحویل، مطابق توضیحات محصول.'
        elif product.need_link and (guide:=destination_guide(product)):
            target.label=guide[0]
            target.widget.attrs.update(dir='auto',placeholder=guide[0])
        if product.target_prompt and product.target_prompt.strip():
            # Django's default form renderer treats help_text as HTML.
            target.help_text=escape(customer_text(product.target_prompt.strip()))
        if not target.required:
            target.label+=' (اختیاری)'
        target.error_messages['required']='اطلاعات مقصد را وارد کنید.'
class TicketForm(forms.ModelForm):
    body=forms.CharField(label='پیام',min_length=5,max_length=5000,widget=forms.Textarea)
    class Meta: model=Ticket;fields=['subject','priority']
class ReplyForm(forms.Form):
    body=forms.CharField(label='پاسخ',min_length=1,max_length=5000,widget=forms.Textarea)
class ChargeForm(forms.Form):
    amount=forms.IntegerField(label='مبلغ شارژ به تومان',min_value=1000,max_value=100000000)

class GiftForm(forms.Form):
    code=forms.CharField(label='کد هدیه',max_length=50,widget=forms.TextInput(attrs={'dir':'ltr'}))
