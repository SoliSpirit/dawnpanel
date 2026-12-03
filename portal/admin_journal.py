from django import forms

from .journal_seo import phrases,SEPARATORS
from .customer_copy import customer_text
from .models import Post


class PostForm(forms.ModelForm):
    class Meta:
        model=Post
        fields='__all__'
        widgets={
            'seo_description':forms.Textarea(attrs={'rows':2,'maxlength':320,'placeholder':'این مقاله به کدام پرسش خواننده پاسخ می‌دهد؟'}),
            'seo_keywords':forms.Textarea(attrs={'rows':2,'maxlength':480,'placeholder':'مثلاً: اسپاتیفای آفلاین، دانلود پلی‌لیست'}),
            'seo_title':forms.TextInput(attrs={'class':'vLargeTextField','placeholder':'اگر خالی باشد، عنوان مقاله استفاده می‌شود.'}),
            'seo_canonical':forms.URLInput(attrs={'dir':'ltr','placeholder':'https://…'}),
        }
        help_texts={
            'slug':'بخش آخر نشانی مقاله. پس از اولین انتشار ثابت می‌ماند تا لینک‌های قبلی کار کنند.',
            'focus_keyword':'عبارتی که خواننده برای یافتن پاسخ این مقاله جست‌وجو می‌کند.',
            'seo_keywords':'عبارت‌ها را با ویرگول فارسی، انگلیسی یا سطر جدید جدا کنید. تکراری‌ها یک‌بار ثبت می‌شوند. گوگل از متاتگ keywords برای رتبه‌بندی استفاده نمی‌کند.',
            'seo_title':'عنوان نتیجهٔ جست‌وجو و اشتراک‌گذاری؛ عنوان بالای متن مقاله را عوض نمی‌کند.',
            'seo_description':'برای نتیجهٔ جست‌وجو و اشتراک‌گذاری است. اگر خالی بماند، خلاصهٔ مقاله استفاده می‌شود.',
            'cover_alt':'آنچه واقعاً در جلد دیده می‌شود. در صورت خالی‌بودن، توضیح پیش‌فرض تصویر به‌کار می‌رود.',
            'seo_canonical':'معمولاً خالی بگذارید تا نشانی همین مقاله استفاده شود. فقط برای نسخهٔ تکراری، نشانی کامل نسخهٔ اصلی را وارد کنید.',
            'seo_noindex':'مقالهٔ منتشرشده همچنان برای خواننده باز می‌شود؛ از نقشهٔ سایت کنار می‌رود و از موتور جست‌وجو خواسته می‌شود آن را نمایه نکند.',
        }

    def clean_slug(self):
        slug=self.cleaned_data['slug']
        if slug!=customer_text(slug):
            raise forms.ValidationError('برای نشانی مقاله، عبارتی دربارهٔ موضوع آن و بدون نام تأمین‌کننده یا مرجع نرخ بنویسید.')
        return slug

    def clean_focus_keyword(self):
        text=self.cleaned_data['focus_keyword']
        if SEPARATORS.search(text):
            raise forms.ValidationError('فقط یک عبارت اصلی بنویسید؛ بقیه را در «کلمات کلیدی مرتبط» بگذارید.')
        return ' '.join(text.split())

    def clean_seo_keywords(self):
        terms=phrases(self.cleaned_data['seo_keywords'])
        if len(terms)>12:raise forms.ValidationError('حداکثر ۱۲ عبارت مرتبط وارد کنید.')
        return '، '.join(terms)
