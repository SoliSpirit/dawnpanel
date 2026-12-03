import io, uuid, warnings
from django import forms
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils.html import format_html
from PIL import Image, ImageOps, UnidentifiedImageError
from .models import Product, ProductVisual

MAX_BYTES=5*1024*1024
MAX_PIXELS=16_000_000

def normalize_product_image(upload):
    if upload.size>MAX_BYTES:
        raise forms.ValidationError('حجم تصویر باید کمتر از ۵ مگابایت باشد.')
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(upload) as image:
                if image.format not in {'JPEG','PNG','WEBP'}:
                    raise forms.ValidationError('فقط تصویر JPG، PNG یا WebP مجاز است.')
                if image.width*image.height>MAX_PIXELS:
                    raise forms.ValidationError('ابعاد تصویر بیش از حد بزرگ است؛ حداکثر ۱۶ مگاپیکسل.')
                image.verify()
            upload.seek(0)
            with Image.open(upload) as source:
                image=ImageOps.exif_transpose(source).convert('RGB')
                image.thumbnail((1600,1600))
                output=io.BytesIO()
                image.save(output,format='WEBP',quality=84,method=4)
        return SimpleUploadedFile(uuid.uuid4().hex+'.webp',output.getvalue(),content_type='image/webp')
    except (UnidentifiedImageError,OSError,ValueError,Image.DecompressionBombError,Image.DecompressionBombWarning) as error:
        raise forms.ValidationError('فایل تصویر معتبر نیست.') from error

class TaxPercentField(forms.DecimalField):
    def to_python(self,value):
        if isinstance(value,str): value=value.replace('٫','.')
        return super().to_python(value)

class ProfitPercentField(TaxPercentField):
    def __init__(self,**kwargs):
        super().__init__(label='درصد سود فروش',min_value=0,max_digits=10,decimal_places=4,
            widget=forms.TextInput(attrs={'inputmode':'decimal','dir':'ltr','placeholder':'مثلاً ۱۲٫۵'}),
            help_text='درصدی که به قیمت پایه اضافه می‌شود، پیش از مالیات. برای فروش بدون سود، صفر وارد کن.',
            **kwargs)


class ProductImageForm(forms.ModelForm):
    product_profit_percent=ProfitPercentField(initial=0)
    tax_percent=TaxPercentField(label='درصد مالیات',min_value=0,max_value=100,max_digits=5,
        decimal_places=2,required=False,initial=0,widget=forms.TextInput(attrs={'inputmode':'decimal','dir':'ltr'}),
        help_text='از ۰ تا ۱۰۰؛ مثلاً ۹٫۵. روی مبلغ فروش همین محصول پس از سود و محاسبه تعداد اعمال می‌شود. صفر یعنی بدون مالیات.')
    plan_name=forms.CharField(label='نام پلن، مثل Plus یا Pro',max_length=80,required=False)
    duration_months=forms.IntegerField(label='مدت اعتبار به ماه',min_value=1,max_value=120,required=False)
    picture=forms.FileField(label='عکس محصول در حالت روز',required=False,help_text='JPG، PNG یا WebP تا ۵ مگابایت؛ تصویر بهینه و بدون اطلاعات اضافی ذخیره می‌شود.')
    night_picture=forms.FileField(label='عکس محصول در حالت شب',required=False,help_text='نسخه جداگانه مخصوص شب؛ بدون این عکس، تصویر شبِ دسته‌بندی نمایش داده می‌شود.')
    remove_night_picture=forms.BooleanField(label='حذف فقط عکس شب',required=False)
    picture_alt=forms.CharField(label='توضیح عکس برای سئو و دسترس‌پذیری',required=False,max_length=160)
    remove_picture=forms.BooleanField(label='حذف هر دو عکس روز و شب محصول',required=False)
    class Meta:
        model=Product
        fields='__all__'
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        if 'name' not in self.fields: return  # Read-only admin view / publication-only form.
        if 'show_on_website' in self.fields:
            self.fields['show_on_website'].help_text='خدمات نوع تلگرام فقط در ربات قابل نمایش‌اند.'
            if self.instance.pk and self.instance.show_on_website and (reason:=self.instance.web_publication_error()):
                self.initial['show_on_website']=False
                self.fields['show_on_website'].help_text=reason+' با ذخیرهٔ این فرم، علامت قدیمیِ سایت هم اصلاح می‌شود.'
        if self.instance.pk and 'tax_percent' in self.fields:
            self.initial['tax_percent']=self.instance.tax_percent
        self.fields['category'].queryset=self.fields['category'].queryset.order_by('sort_order','name')
        self.fields['description'].widget.attrs.update(rows=5,placeholder='ویژگی‌ها، مدت اشتراک و شرایط تحویل محصول را بنویسید…')
        self.fields['name'].widget.attrs['placeholder']='مثلاً اشتراک یک‌ماهه…'
        self.fields['target_prompt'].widget.attrs.update(rows=3,placeholder='چه اطلاعاتی از خریدار لازم دارید؟')
        self.fields['seo_description'].widget=forms.Textarea(attrs={'rows':3,'maxlength':160})
        for name in ['picture','night_picture']:self.fields[name].widget.attrs['accept']='image/jpeg,image/png,image/webp'
        self.fields['price_per'].help_text='قیمت بالا برای چند عدد است؟ برای اشتراک تکی: ۱؛ برای خدمات هزار‌تایی: ۱۰۰۰.'
        if self.instance.pk:
            self.fields['price_per'].disabled=True
            from django.urls import reverse
            self.fields['price_per'].help_text=format_html('<a href="{}">تنظیم مبنای قیمت</a> · تکی، هزار‌تایی یا تعداد دلخواه',
                                                           reverse('admin:pack_editor',args=[self.instance.pk]))
        self.fields['max_order'].help_text='اختیاری؛ خالی یعنی بدون سقف.'
        self.fields['target_type'].label='نوع مقصد در ربات'
        target_choices=[('channel_group','لینک کانال یا گروه'),('numeric_id','شناسه عددی'),('email','ایمیل خریدار'),('username','نام کاربری تلگرام'),('custom','اطلاعات دلخواه'),('none','بدون دریافت اطلاعات')]
        current=self.instance.target_type
        if current and current not in dict(target_choices):target_choices.append((current,current))
        self.fields['target_type'].widget=forms.Select(choices=target_choices)
        self.fields['need_link'].help_text='اگر لینک، شناسه یا ایمیل برای تحویل لازم است، فعال بماند.'
        if self.instance.pk and self.instance.visual:
            self.fields['picture_alt'].initial=self.instance.visual.alt_text
            self.fields['plan_name'].initial=self.instance.visual.plan_name
            self.fields['duration_months'].initial=self.instance.visual.duration_months
    def clean_picture(self):
        upload=self.cleaned_data.get('picture')
        return normalize_product_image(upload) if upload else None
    def clean_night_picture(self):
        upload=self.cleaned_data.get('night_picture')
        return normalize_product_image(upload) if upload else None

def save_product_picture(product,form):
    picture=form.cleaned_data.get('picture')
    night_picture=form.cleaned_data.get('night_picture')
    visual=ProductVisual.objects.filter(product_id=product.pk).first()
    if picture or night_picture or visual or any(form.cleaned_data.get(k) for k in ('plan_name','duration_months','picture_alt')):
        visual=visual or ProductVisual(product_id=product.pk,image='')
        if picture: visual.image=picture
        if night_picture: visual.night_image=night_picture
        elif form.cleaned_data.get('remove_night_picture'): visual.night_image=''
        visual.alt_text=form.cleaned_data.get('picture_alt','')
        if 'plan_name' in form.cleaned_data:visual.plan_name=form.cleaned_data['plan_name']
        if 'duration_months' in form.cleaned_data:visual.duration_months=form.cleaned_data['duration_months']
        if form.cleaned_data.get('remove_picture'):
            visual.image='';visual.night_image='';visual.alt_text=''
            if not visual.plan_name and not visual.duration_months:
                if visual.pk:visual.delete()
            else:visual.save()
        else:visual.save()
    product.__dict__.pop('_visual_cache',None)
