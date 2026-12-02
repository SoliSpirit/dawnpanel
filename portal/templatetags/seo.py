import json
from django import template
from django.utils.safestring import mark_safe
from django.templatetags.static import static
from django.utils.encoding import iri_to_uri
from portal.catalog_pages import section_url
from portal.journal_seo import post_seo
from .storefront import product_image,post_image,post_image_alt,storefront_description
register=template.Library()
@register.simple_tag(takes_context=True)
def structured_data(context):
    request=context['request'];base='https://dawnpanel.ir'
    data={'@context':'https://schema.org','@type':'WebSite','name':'دان پنل','url':base,'inLanguage':'fa-IR','potentialAction':{'@type':'SearchAction','target':base+'/services/?q={search_term_string}','query-input':'required name=search_term_string'}}
    post=context.get('post');product=context.get('product')
    if request.path=='/contact/':
        data={'@context':'https://schema.org','@type':'ContactPage','name':'ارتباط با دان‌پنل','url':base+'/contact/','inLanguage':'fa-IR','description':context.get('description',''),'mainEntity':{'@type':'Organization','name':'دان‌پنل','url':base,'contactPoint':{'@type':'ContactPoint','contactType':'customer support','availableLanguage':'Persian','url':base+'/contact/'}}}
    if context.get('landing'):
        heading=context['catalog_heading']
        data={'@context':'https://schema.org','@type':'CollectionPage','name':heading,
              'description':context['description'],'url':page_seo(context)['canonical'],'inLanguage':'fa-IR'}
    if post:
        meta=post_seo(post)
        data={'@context':'https://schema.org','@type':'BlogPosting','headline':post.title,'description':meta['description'],'datePublished':post.publication_time.isoformat(),'dateModified':post.updated_at.isoformat(),'url':meta['url'],'inLanguage':'fa-IR','author':{'@type':'Organization','name':'تحریریه دان پنل','url':base+'/about/'},'publisher':{'@type':'Organization','name':'دان پنل','url':base}}
        if meta['terms']:data['keywords']=meta['terms']
        if meta['title']!=post.title:data['alternativeHeadline']=meta['title']
    elif product:
        data={'@context':'https://schema.org','@type':'Service','name':product.name,'description':product.seo_description or storefront_description(product),'url':base+product.get_absolute_url(),'serviceType':product.get_platform_display(),'provider':{'@type':'Organization','name':'دان پنل','url':base}}
    if post:
        data['image']=base+post_image(post)
        data['mainEntityOfPage']={'@type':'WebPage','@id':meta['url']}
    if product:
        data['image']='https://dawnpanel.ir'+product_image(product)
        if product.platform=='ai':
            data['@type']='Product'
            data['sku']=str(product.pk)
            data.pop('serviceType',None)
            data.pop('provider',None)
        if context.get('sold_out') or context.get('orderable'):
            offer={'@type':'Offer','url':data['url'],'availability':'https://schema.org/'+(
                'OutOfStock' if context.get('sold_out') else 'InStock'),'seller':{'@type':'Organization','name':'دان پنل'},
                'description':f'مبلغ برای {product.min_order} عدد طبق شرایط محصول'}
            if context.get('listed_total') is not None:offer.update(price=context['listed_total']*10,priceCurrency='IRR')
            data['offers']=offer
    if data['@type']!='Product': data['inLanguage']='fa-IR'
    payload=json.dumps(data,ensure_ascii=False).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
    result='<script type="application/ld+json">'+payload+'</script>'
    trail=None
    if product:
        trail=[('خانه','/'),('فروشگاه','/services/')]
        if context.get('family'):trail.append((context['family'].label,section_url(context['family'].section)))
        trail.append((product.name,product.get_absolute_url()))
    elif context.get('landing'):trail=[('خانه','/'),('فروشگاه','/services/'),(context['catalog_heading'],section_url(context['landing']))]
    elif post:trail=[('خانه','/'),('مجله دان‌پنل','/blog/'),(post.title,post.get_absolute_url())]
    if trail:
        breadcrumb={'@context':'https://schema.org','@type':'BreadcrumbList','itemListElement':[{'@type':'ListItem','position':i,'name':name,'item':base+url} for i,(name,url) in enumerate(trail,1)]}
        result+='<script type="application/ld+json">'+json.dumps(breadcrumb,ensure_ascii=False).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')+'</script>'
    if request.path=='/':
        organization={'@context':'https://schema.org','@type':'Organization','name':'دان‌پنل','url':base,'logo':base+static('brand/dawn-mark.svg')}
        result+='<script type="application/ld+json">'+json.dumps(organization,ensure_ascii=False)+'</script>'
    return mark_safe(result)

@register.simple_tag(takes_context=True)
def page_seo(context):
    request=context['request'];product=context.get('product')
    title=context.get('title') or 'دان پنل | اشتراک هوش مصنوعی و خدمات دیجیتال'
    description=context.get('description') or 'فروشگاه اشتراک هوش مصنوعی و خدمات پیام‌رسان با حساب یکپارچه و پشتیبانی تیکتی در دان پنل.'
    image=product_image(product) if product else post_image(context['post']) if context.get('post') else static('artwork/hero-light.webp')
    private=context.get('private_page') or request.path.startswith(('/account/','/login/','/admin/','/manage/','/staff/','/payment/'))
    filtered=context.get('landing_empty') or any(request.GET.get(key) for key in ('q','platform','category','section','sort','collection'))
    canonical='https://dawnpanel.ir'+iri_to_uri(product.get_absolute_url() if product else context.get('catalog_path',request.path))
    page=context.get('page')
    if page and page.number>1 and not filtered:
        canonical+='?page='+str(page.number)
        title+=' | صفحه '+str(page.number)
    post=context.get('post')
    result={'title':title,'description':description,'canonical':canonical}
    if post:result.update(post_seo(post))
    return {**result,'image':'https://dawnpanel.ir'+image,'image_alt':post_image_alt(post) if post else title,
            'robots':'noindex,nofollow' if private else 'noindex,follow' if filtered or (post and post.seo_noindex) else 'index,follow,max-image-preview:large'}
