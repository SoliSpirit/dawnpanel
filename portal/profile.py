import base64,hashlib,re
from django import forms
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from cryptography.fernet import Fernet
import jdatetime


@sensitive_variables('key')
def profile_cipher():
    key=settings.PROFILE_ENCRYPTION_KEY
    if not key:
        if settings.PRODUCTION: raise ImproperlyConfigured('Private profile encryption key is required')
        key=base64.urlsafe_b64encode(hashlib.sha256(('local-profile:'+settings.SECRET_KEY).encode()).digest())
    return Fernet(key)


def digits(value):
    return value.translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩','01234567890123456789'))


@sensitive_variables('code')
def encrypt_national_code(code):
    return profile_cipher().encrypt(code.encode()).decode()


class NationalCodeInput(forms.TextInput):
    def format_value(self,value):
        # Also omit submitted digits when another field fails validation.
        return None


class RegistrationForm(forms.Form):
    first_name=forms.CharField(label='نام',max_length=150,widget=forms.TextInput(attrs={'autocomplete':'given-name'}))
    last_name=forms.CharField(label='نام خانوادگی',max_length=150,widget=forms.TextInput(attrs={'autocomplete':'family-name'}))
    national_code=forms.CharField(label='کد ملی',max_length=10,help_text='۱۰ رقم، بدون خط تیره. در صورت خطای فرم، دوباره وارد کنید.',
        widget=NationalCodeInput(attrs={'inputmode':'numeric','dir':'ltr','autocomplete':'off'}))
    birth_date=forms.CharField(label='تاریخ تولد شمسی',max_length=10,help_text='مثلاً ۱۳۸۰/۰۱/۱۵ یا ۱۳۸۰۰۱۱۵',
        widget=forms.TextInput(attrs={'inputmode':'numeric','dir':'ltr','placeholder':'۱۳۸۰/۰۱/۱۵'}))

    def clean_national_code(self):
        code=digits(self.cleaned_data['national_code'].strip())
        if not code:return ''
        if not re.fullmatch('[0-9]{10}',code) or len(set(code))==1:
            raise forms.ValidationError('کد ملی معتبرِ ۱۰ رقمی وارد کنید.')
        remainder=sum(int(code[i])*(10-i) for i in range(9))%11
        if int(code[-1])!=(remainder if remainder<2 else 11-remainder):
            raise forms.ValidationError('رقم کنترلی کد ملی صحیح نیست.')
        return code

    def clean_birth_date(self):
        value=digits(self.cleaned_data['birth_date'].strip()).replace('-','/')
        if not value:return None
        try:
            if re.fullmatch(r'[0-9]{8}',value):value=f'{value[:4]}/{value[4:6]}/{value[6:]}'
            if not re.fullmatch(r'[0-9]{4}/[0-9]{1,2}/[0-9]{1,2}',value):raise ValueError
            year,month,day=map(int,value.split('/'))
            birthday=jdatetime.date(year,month,day).togregorian()
            if year<1200 or birthday>timezone.localdate():raise ValueError
            return birthday
        except (ValueError,OverflowError):
            raise forms.ValidationError('یک تاریخ شمسی معتبر وارد کنید؛ تاریخ تولد نمی‌تواند در آینده باشد.') from None


class ProfileForm(RegistrationForm):
    email=forms.EmailField(label='ایمیل',max_length=254,required=False,widget=forms.EmailInput(attrs={'autocomplete':'email','dir':'ltr'}))
    clear_national_code=forms.BooleanField(label='حذف کد ملی ذخیره‌شده',required=False)
    province=forms.CharField(label='استان',max_length=80,required=False,widget=forms.TextInput(attrs={'autocomplete':'address-level1'}))
    city=forms.CharField(label='شهر',max_length=80,required=False,widget=forms.TextInput(attrs={'autocomplete':'address-level2'}))

    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        for key in RegistrationForm.base_fields:self.fields[key].required=False
        self.fields['national_code'].help_text='برای نگه‌داشتن کد قبلی، خالی بگذارید. برای جایگزینی، کد ۱۰ رقمی را وارد کنید.'
