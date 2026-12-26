"""Private, durable customer events; no identity documents or message bodies."""
from django.db.models.signals import post_save
from django.dispatch import receiver
from .models import Account,TicketMessage
from .native_notices import native_event


@receiver(post_save,sender=Account,dispatch_uid='portal.customer.signup')
def signup_notice(sender,instance,created,raw,**kwargs):
    if created and not raw:
        native_event('customer_signup',instance.pk,f'customer-signup:{instance.pk}',
                     '👤 مشتری جدید در سایت ثبت‌نام کرد.')


@receiver(post_save,sender=TicketMessage,dispatch_uid='portal.customer.ticket')
def ticket_notice(sender,instance,created,raw,**kwargs):
    if created and not raw and not instance.author.is_staff:
        native_event('web_ticket',instance.ticket_id,f'customer-ticket-message:{instance.pk}',
                     '🎫 پیام جدید مشتری در تیکت سایت ثبت شد.')
