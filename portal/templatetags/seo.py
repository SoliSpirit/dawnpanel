import json
from django import template
from django.utils.safestring import mark_safe
from django.templatetags.static import static
from django.utils.encoding import iri_to_uri
from portal.catalog_pages import section_url
from portal.customer_copy import customer_text
from portal.journal_seo import post_seo
from .storefront import post_image,post_image_alt
from .ui import fa_number
register=template.Library()


def plan_entity(context,base):
    p=context['product'];family=context['family'];page=context['plan_page']
    url=base+p.get_absolute_url()
    data={'@context':'https://schema.org','@type':'Product' if page['digital'] else 'Service',
          '@id':url+'#plan','url':url,'mainEntityOfPage':url,'name':page['heading'],'category':family.label,
          'description':page['description'],'image':base+context['plan_art']['image']}
    if page['digital']:data['sku']=str(p.pk)
    else:data.update(serviceType=family.label,provider={'@type':'Organization','name':'دان‌پنل','url':base})
    if context.get('sold_out') or context.get('orderable'):
        offer={'@type':'Offer','url':url,'availability':'https://schema.org/'+(
            'OutOfStock' if context.get('sold_out') else 'InStock'),
            'seller':{'@type':'Organization','name':'دان‌پنل','url':base},
            'description':f'مبلغ سفارش برای {fa_number(p.min_order)} عدد'}
        if context.get('listed_total') is not None:
            offer.update(price=context['listed_total']*10,priceCurrency='IRR')
            if p.min_order!=1:
                offer['priceSpecification']={'@type':'UnitPriceSpecification','price':offer['price'],'priceCurrency':'IRR',
                    'referenceQuantity':{'@type':'QuantitativeValue','value':p.min_order,'unitText':'عدد'}}
        data['offers']=offer
    return data


@register.simple_tag(takes_context=True)
def structured_data(context):
    if context.get('private_page'):return ''
    request=context['request'];base='https://dawnpanel.ir'
    data={'@context':'https://schema.org','@type':'WebSite','@id':base+'/#website',
          'name':'دان‌پنل','alternateName':['DawnPanel','Dawn Panel','دان پنل'],
          'url':base+'/','inLanguage':'fa-IR','publisher':{'@id':base+'/#organization'}}
    post=context.get('post');product=context.get('product')
    if request.path=='/contact/':
        data={'@context':'https://schema.org','@type':'ContactPage','name':'ارتباط با دان‌پنل','url':base+'/contact/','inLanguage':'fa-IR','description':context.get('description',''),'mainEntity':{'@type':'Organization','name':'دان‌پنل','url':base,'contactPoint':{'@type':'ContactPoint','contactType':'customer support','availableLanguage':'Persian','url':base+'/contact/'}}}
    if context.get('landing'):
        heading=context['catalog_heading']
        data={'@context':'https://schema.org','@type':'CollectionPage','name':heading,
               'description':context['description'],'url':page_seo(context)['canonical'],'inLanguage':'fa-IR'}
    if context.get('family_picker'):
        family=context['family']
        data={'@context':'https://schema.org','@type':'CollectionPage','name':family.name,
              'url':base+family.plans_url,'description':context['description'],'image':base+context['family_art']['image'],
              'mainEntity':{'@type':'ItemList','numberOfItems':len(family.plans),'itemListElement':[
                  {'@type':'ListItem','position':i,'url':base+p.get_absolute_url(),
                   'name':customer_text((p.visual.plan_name if p.visual else '') or p.name)}
                  for i,p in enumerate(family.plans,1)]}}
    if post:
        meta=post_seo(post)
        data={'@context':'https://schema.org','@type':'BlogPosting','headline':customer_text(post.title),'description':meta['description'],'datePublished':post.publication_time.isoformat(),'dateModified':post.updated_at.isoformat(),'url':meta['url'],'inLanguage':'fa-IR','author':{'@type':'Organization','name':'تحریریه دان پنل','url':base+'/about/'},'publisher':{'@type':'Organization','name':'دان پنل','url':base}}
        if meta['terms']:data['keywords']=meta['terms']
        if meta['title']!=data['headline']:data['alternativeHeadline']=meta['title']
    if post:
        data['image']=base+post_image(post)
        data['mainEntityOfPage']={'@type':'WebPage','@id':meta['url']}
    if context.get('plan_page'):data=plan_entity(context,base)
    if data['@type'] not in ('Product','Service'): data['inLanguage']='fa-IR'
    payload=json.dumps(data,ensure_ascii=False).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
    result='<script type="application/ld+json">'+payload+'</script>'
    trail=None
    if context.get('plan_page'):
        trail=[('خانه','/'),('فروشگاه','/services/')]
        if context.get('family'):trail.append((context['family'].label,section_url(context['family'].section)))
        trail.append((context['plan_page']['heading'],product.get_absolute_url()))
    elif context.get('family_picker'):
        trail=[('خانه','/'),('فروشگاه','/services/'),(family.label,section_url(family.section)),(family.name,family.plans_url)]
    elif context.get('landing'):trail=[('خانه','/'),('فروشگاه','/services/'),(context['catalog_heading'],section_url(context['landing']))]
    elif post:trail=[('خانه','/'),('مجله دان‌پنل','/blog/'),(data['headline'],post.get_absolute_url())]
    if trail:
        breadcrumb={'@context':'https://schema.org','@type':'BreadcrumbList','itemListElement':[{'@type':'ListItem','position':i,'name':name,'item':base+url} for i,(name,url) in enumerate(trail,1)]}
        result+='<script type="application/ld+json">'+json.dumps(breadcrumb,ensure_ascii=False).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')+'</script>'
    if request.path=='/':
        organization={'@context':'https://schema.org','@type':'Organization','@id':base+'/#organization',
                      'name':'دان‌پنل','alternateName':['DawnPanel','Dawn Panel','دان پنل'],
                      'url':base+'/','logo':base+static('brand/dawn-horizon.svg')}
        result+='<script type="application/ld+json">'+json.dumps(organization,ensure_ascii=False)+'</script>'
    return mark_safe(result)

@register.simple_tag(takes_context=True)
def page_seo(context):
    request=context['request'];product=context.get('product')
    title=context.get('title') or 'دان پنل | اشتراک هوش مصنوعی و خدمات دیجیتال'
    description=context.get('description') or 'فروشگاه اشتراک هوش مصنوعی و خدمات پیام‌رسان با حساب یکپارچه و پشتیبانی تیکتی در دان پنل.'
    art=context.get('plan_art') or context.get('family_art')
    image=art['image'] if art else post_image(context['post']) if context.get('post') else static('artwork/hero-light.webp')
    private=context.get('private_page') or request.path.startswith(('/account/','/login/','/admin/','/manage/','/staff/','/payment/'))
    filtered=context.get('landing_empty') or any(request.GET.get(key) for key in ('q','platform','category','section','sort','collection'))
    if context.get('family_picker') and 'plan' in request.GET:filtered=True
    canonical='https://dawnpanel.ir'+iri_to_uri(product.get_absolute_url() if product else context.get('catalog_path',request.path))
    page=context.get('page')
    if page and page.number>1 and not filtered:
        canonical+='?page='+str(page.number)
        title+=' | صفحه '+str(page.number)
    post=context.get('post')
    result={'title':title,'description':description,'canonical':canonical}
    if post:result.update(post_seo(post))
    if not private and context.get('plan_page',{}).get('digital'):
        result['og_type']='product'
        if context.get('listed_total') is not None:result['price_irr']=context['listed_total']*10
    return {**result,'image':'https://dawnpanel.ir'+image,'image_alt':art['alt'] if art else post_image_alt(post) if post else title,
            'robots':'noindex,nofollow' if private else 'noindex,follow' if filtered or (post and post.seo_noindex) else 'index,follow,max-image-preview:large'}
