from types import SimpleNamespace
from unittest.mock import patch
from django.test import SimpleTestCase
from .customer_notices import signup_notice,ticket_notice


class CustomerNoticeTests(SimpleTestCase):
    def test_new_product_review_can_edit_order_limits(self):
        from .source_drafts import DraftEdits
        form=DraftEdits({'merchant_name':'نام بررسی‌شده','min_order':'۱۰','max_order':'۱۰۰','sale_price':'۲۰۰۰'})
        self.assertTrue(form.is_valid(),form.errors)
        self.assertEqual((form.cleaned_data['min_order'],form.cleaned_data['max_order']),(10,100))
        invalid=DraftEdits({'merchant_name':'نام','min_order':'100000001'})
        self.assertFalse(invalid.is_valid())

    @patch('portal.customer_notices.native_event')
    def test_registration_notifies_only_new_accounts(self,event):
        account=SimpleNamespace(pk=11)
        signup_notice(None,account,True,False)
        signup_notice(None,account,False,False)
        signup_notice(None,account,True,True)
        event.assert_called_once_with('customer_signup',11,'customer-signup:11',
                                      '👤 مشتری جدید در سایت ثبت‌نام کرد.')

    @patch('portal.customer_notices.native_event')
    def test_only_customer_ticket_messages_notify_without_private_body(self,event):
        message=SimpleNamespace(pk=12,ticket_id=13,author=SimpleNamespace(is_staff=False))
        ticket_notice(None,message,True,False)
        message.author.is_staff=True
        ticket_notice(None,message,True,False)
        self.assertEqual(event.call_count,1)
        self.assertEqual(event.call_args.args[:3],('web_ticket',13,'customer-ticket-message:12'))
