"""Website publication outlives stock. Website/channel and category visibility remain explicit."""
from django.db.models import Q
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import Category, Product, PublishedWebPlan, SourceProduct


def website_scope(using='default'):
    return Product.objects.using(using).filter(Product.web_eligible(),category__is_active=True,show_on_website=True)


def published_products():
    return website_scope().filter(Q(is_active=True) | Q(pk__in=PublishedWebPlan.objects.values('product_id')))


def remember_published(using='default',**scope):
    qs=website_scope(using).filter(is_active=True,**scope)
    markers=PublishedWebPlan.objects.using(using)
    ids=qs.exclude(pk__in=markers.values('product_id')).order_by().values_list('pk',flat=True)
    markers.bulk_create([PublishedWebPlan(product_id=pk) for pk in ids],ignore_conflicts=True,batch_size=500)


@receiver(post_save,sender=Product,dispatch_uid='portal.web_publication.product')
def product_saved(sender,instance,raw,using,update_fields,**kwargs):
    if not raw and instance.is_active and instance.show_on_website and (
            update_fields is None or {'category','platform','show_on_website','is_active'} & update_fields):
        remember_published(using,pk=instance.pk)


@receiver(post_save,sender=Category,dispatch_uid='portal.web_publication.category')
def category_saved(sender,instance,raw,using,created,update_fields,**kwargs):
    if not raw and not created and instance.is_active and (update_fields is None or 'is_active' in update_fields):
        remember_published(using,category_id=instance.pk)


@receiver(post_save,sender=SourceProduct,dispatch_uid='portal.web_publication.mapping')
def mapping_created(sender,instance,raw,using,created,**kwargs):
    if created and not raw:
        remember_published(using,pk=instance.product_id,platform='other')
