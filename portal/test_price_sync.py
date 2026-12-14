from datetime import timedelta
from unittest.mock import patch
from unittest import skipUnless
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.contrib.auth.models import User, Permission
from django.db import connection, close_old_connections
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.utils import timezone

from .models import Category, LegacyUser, Order, Product, SourceProduct, SourceSyncSettings
from .price_sync import apply_proposal, reject_proposal, sync_source
from .services import BusinessError, public_products
from .supplier_clients import DenaTable, SupplierError


@override_settings(STORAGES={'default':{'BACKEND':'django.core.files.storage.FileSystemStorage'},
                            'staticfiles':{'BACKEND':'django.contrib.staticfiles.storage.StaticFilesStorage'}})
class PriceSyncTests(TransactionTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with connection.schema_editor() as editor:
            editor.create_model(Category)
            editor.create_model(Product)
            editor.create_model(LegacyUser)
            editor.create_model(Order)

    @classmethod
    def tearDownClass(cls):
        with connection.schema_editor() as editor:
            editor.delete_model(Order)
            editor.delete_model(LegacyUser)
            editor.delete_model(Product)
            editor.delete_model(Category)
        super().tearDownClass()

    def setUp(self):
        Order.objects.all().delete()
        LegacyUser.objects.all().delete()
        Product.objects.all().delete()
        Category.objects.all().delete()
        self.category=Category.objects.create(name='Test')
        self.product=Product.objects.create(pk=1001,name='Test plan',category=self.category,price=1000,price_per=1,
                                            min_order=1,platform='ai',show_on_website=True)
        self.link=SourceProduct.objects.create(source='premstore',external_id='11',
                                               product_id=self.product.pk,last_price=1000,available=True)
        self.config,_=SourceSyncSettings.objects.get_or_create(source='premstore')
        self.rows=[{'external_id':'11','price':1100,'price_per':1,'available':True}]

    def fetch(self):
        with patch('portal.price_sync.fetch_catalogue',return_value=self.rows):
            return sync_source('premstore')

    def test_default_fetch_does_not_apply_until_approved(self):
        self.fetch()
        self.product.refresh_from_db()
        self.link.refresh_from_db()
        self.assertEqual(self.product.price,1000)
        self.assertEqual(self.link.proposed_price,1100)
        self.assertTrue(apply_proposal(self.link.pk))
        self.product.refresh_from_db()
        self.assertEqual(self.product.price,1100)
        with self.assertRaises(BusinessError):apply_proposal(self.link.pk)

    def test_manual_edit_between_fetch_and_approval_is_preserved(self):
        self.fetch()
        Product.objects.filter(pk=self.product.pk).update(price=1234)
        self.assertFalse(apply_proposal(self.link.pk))
        self.product.refresh_from_db()
        self.assertEqual(self.product.price,1234)

    @override_settings(BOT_CONFIG={'telegram':{'admin_ids':[71]}})
    def test_catalog_changes_include_unmapped_arrivals_and_removals_only_on_complete_scans(self):
        from .models import SourceChange,PriceReviewBatch,SupplierCatalogSnapshot
        from .telegram_reviews import requested_changes
        self._tools_staff('view_product','view_sourceproduct')
        self.rows[0]['price']=1000
        self.fetch()
        self.rows.append(dict(self.rows[0],external_id='new',name='New <plan>',price=400))
        self.rows[0]['price']=1200
        batch=self.fetch()['review_batch']
        events=SourceChange.objects.filter(batch_id=batch)
        self.assertEqual(set(events.values_list('kind','before','after')),{('added',None,400),('price',1000,1200)})
        new=events.get(kind='added')
        self.assertContains(self.client.get(f'/admin/prices/reviews/{batch}/'),'New &lt;plan&gt;')
        self.assertIn('New &lt;plan&gt;',requested_changes(71,f'cd:{batch}:1:{new.pk}')['text'])
        self.assertFalse(SourceProduct.objects.filter(external_id='new').exists())
        self.rows=[dict(self.rows[0],price=1250,available=False)]
        with patch('portal.price_sync.fetch_catalogue',return_value=self.rows):
            sync_source('premstore',link_ids=[self.link.pk])
        baseline=SupplierCatalogSnapshot.objects.get(pk='premstore').entries
        with patch('portal.price_sync.fetch_catalogue',side_effect=SupplierError('offline')):
            with self.assertRaises(SupplierError):sync_source('premstore')
        self.assertEqual(baseline,SupplierCatalogSnapshot.objects.get(pk='premstore').entries)
        b=PriceReviewBatch.objects.get(pk=self.fetch()['review_batch'])
        removed=b.changes.get(kind='removed');self.assertEqual((removed.external_id,removed.before,removed.after),('new',400,None))
        e=b.changes.get(kind='price');self.assertEqual((e.before,e.after,e.was_available,e.available),(1200,1250,True,False))
        self.assertFalse(PriceReviewBatch.objects.get(pk=self.fetch()['review_batch']).changes.exists())
        self.product.refresh_from_db();self.assertEqual(self.product.price,1000)

    def test_quiet_scheduled_scan_keeps_existing_pending_message_actionable(self):
        from .models import OperationNotice
        from .price_sync import apply_proposal
        self.fetch();self.link.refresh_from_db();observed=self.link.observed_at
        SourceSyncSettings.objects.filter(pk=self.config.pk).update(enabled=True,last_attempt=timezone.now()-timedelta(days=1))
        with patch('portal.price_sync.fetch_catalogue',return_value=self.rows):
            result=sync_source('premstore',due_only=True)
        self.assertTrue(result['unchanged_catalog']);self.assertEqual(OperationNotice.objects.filter(topic='price_review').count(),1)
        self.assertTrue(apply_proposal(self.link.pk,expected_observed_at=observed))

    def _due(self):
        SourceSyncSettings.objects.filter(pk=self.config.pk).update(enabled=True,last_attempt=timezone.now()-timedelta(days=1))
        with patch('portal.price_sync.fetch_catalogue',return_value=self.rows):
            return sync_source('premstore',due_only=True)

    def _report_client(self):
        """Real PTB update parsing, handler and database; only the network is mocked."""
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import Mock
        from telegram import Bot,Update
        from telegram.ext import CallbackQueryHandler
        from .telegram_review_handler import REPORT_CALLBACK,report_callback
        bot=Mock(spec=Bot)
        handler=CallbackQueryHandler(report_callback,pattern=REPORT_CALLBACK,block=False)
        def tap(data,mid,uid=71,kind='private'):
            chat=uid if kind=='private' else -100001
            u=Update.de_json({'update_id':5,'callback_query':{'id':'tap','chat_instance':'test','data':data,
                'from':{'id':uid,'first_name':'Admin','is_bot':False},
                'message':{'chat':{'id':chat,'type':kind},'message_id':mid,'date':100,'text':'report'}}},bot)
            match=handler.check_update(u);self.assertTrue(match)
            asyncio.run(handler.handle_update(u,None,match,SimpleNamespace(bot=bot)))
        return bot,tap

    @override_settings(BOT_CONFIG={'telegram':{'admin_ids':[71]}})
    def test_delivery_time_change_keeps_original_price_tap_and_transport_failure_never_replays_it(self):
        from telegram.error import BadRequest,TimedOut
        from .models import Audit,OrderDelivery,PriceReviewBatch,ProductSaleOverride,ProductTax
        from .report_archive import archive_plan
        from .telegram_reviews import telegram_digest
        ProductSaleOverride.objects.create(product=self.product,amount=1450,units=1)
        ProductTax.objects.create(product=self.product,percent=9)
        self.rows[0].update(name='Same plan',price=1000,public_details={'eta':'2 days'});self.fetch()
        self.rows[0]['price']=1100
        b=PriceReviewBatch.objects.get(pk=self._due()['review_batch']);i=b.items.get()
        OrderDelivery.objects.filter(operation__reference=b.pk,recipient=71).update(state='sent',message_id=33)
        msg=telegram_digest(b.pk)
        self.assertIn('فروش ثابت پیش از مالیات: <b>۱٬۴۵۰ تومان</b> برای هر ۱ عدد (بدون تغییر)',msg['text'])
        keys=msg['reply_markup']['inline_keyboard']
        self.assertIn('بررسی و تأیید',keys[0][0]['text'])
        event=next(k['callback_data'] for row in keys for k in row if ':event:' in k.get('callback_data',''))
        bot,tap=self._report_client();tap(event,33)
        def rendered():return bot.edit_message_text.await_args.kwargs['reply_markup'].inline_keyboard
        entry=rendered()[0][0].callback_data
        self.assertEqual(entry,f'pr:{b.pk}:1:detailp:{i.pk}')
        self.assertNotIn(b.pk,[old.pk for old in archive_plan()['rows']])
        tap(entry,33);approve=rendered()[0][0].callback_data
        self.assertEqual(approve,f'pr:{b.pk}:1:approvep:{i.pk}')
        self.assertIn('۱٬۴۵۰',bot.edit_message_text.await_args.kwargs['text'])
        self.assertFalse(Audit.objects.filter(action='source.price.apply').exists())
        bot.answer_callback_query.side_effect=BadRequest('Query is too old test-private-token')
        bot.edit_message_text.side_effect=TimedOut('test-private-token')
        with self.assertLogs('dawnpanel.reviews',level='WARNING') as logs:tap(approve,33)
        log=' '.join(logs.output);self.assertIn('ack failed',log);self.assertIn('edit failed',log)
        self.assertNotIn('test-private-token',log)
        fallback=bot.send_message.await_args.kwargs
        self.assertIn('تأیید شد',fallback['text']);self.assertEqual(fallback['chat_id'],71)
        self.assertTrue(all(k.url and not k.callback_data for row in fallback['reply_markup'].inline_keyboard for k in row))
        bot.answer_callback_query.side_effect=bot.edit_message_text.side_effect=None
        tap(approve,33);i.refresh_from_db();self.product.refresh_from_db()
        self.assertIn('قبلاً بررسی',bot.edit_message_text.await_args.kwargs['text'])
        self.assertEqual((self.product.price,self.product.fixed_sale,self.product.tax_percent,i.decision),(1100,1450,9,'applied'))
        self.assertEqual(Audit.objects.filter(action='source.price.apply').count(),1)

    @override_settings(BOT_CONFIG={'telegram':{'admin_ids':[71]}})
    def test_latest_ready_report_supersedes_equal_price(self):
        from .models import PriceReviewBatch,PriceReviewItem
        from .review_queue import live_pending,display_row,merchant_still_matches
        old=PriceReviewBatch.objects.get(pk=self.fetch()['review_batch'])
        item=old.items.get()
        newer=PriceReviewBatch.objects.create(kind='manual',ready=False)
        fields={f.attname:getattr(item,f.attname) for f in PriceReviewItem._meta.fields
                if f.name not in ('id','batch')}
        fresh=PriceReviewItem.objects.create(batch=newer,**fields)
        self.assertTrue(live_pending(old).exists())
        newer.ready=True;newer.save(update_fields=['ready'])
        self.assertFalse(live_pending(old).exists())
        self.assertTrue(live_pending(newer).filter(pk=fresh.pk).exists())
        self.assertFalse(display_row(old.items.annotate(merchant_matches=merchant_still_matches()).get()).editable)
        from .review_queue import decide
        self.assertEqual(decide(old.pk,item_pk=item.pk,telegram_id=71),(0,1))
        item.refresh_from_db()
        self.assertNotEqual(item.decision,'applied')

    @override_settings(BOT_CONFIG={'telegram':{'admin_ids':[71,81]}})
    def test_archive_locates_only_a_subscribers_sent_original_never_grants_new_approval_controls(self):
        from .models import Audit,NoticePreference,OrderDelivery,PriceReviewBatch
        from .telegram_reviews import telegram_digest
        b=PriceReviewBatch.objects.get(pk=self.fetch()['review_batch']);i=b.items.get()
        d=OrderDelivery.objects.get(operation__reference=b.pk,recipient=71)
        archive=f'cd:{b.pk}:1:{b.changes.get().pk}'
        bot,tap=self._report_client()
        def markup():return bot.edit_message_text.await_args.kwargs['reply_markup'].inline_keyboard
        tap(archive,98)
        self.assertNotIn('cr:',str(markup()))
        d.state='sent';d.message_id=33;d.save()
        tap(archive,98);jump=markup()[0][0].callback_data
        self.assertIn('فقط‌خواندنی',bot.edit_message_text.await_args.kwargs['text'])
        self.assertEqual(jump,f'cr:{b.pk}:{i.pk}');self.assertNotIn('pr:',str(markup()))
        tap(archive,98,uid=81);self.assertNotIn('cr:',str(markup()))
        tap(jump,98)
        self.assertEqual(bot.edit_message_text.await_args.kwargs['message_id'],33)
        approve=markup()[0][0].callback_data;self.assertIn(':approvep:',approve)
        pointer=bot.send_message.await_args.kwargs
        self.assertEqual((pointer['chat_id'],pointer['reply_parameters'].message_id,pointer['reply_parameters'].allow_sending_without_reply),(71,33,False))
        self.assertNotIn('reply_markup',pointer)
        self.assertEqual(Audit.objects.filter(action='source.price.apply').count(),0)
        bot.edit_message_text.reset_mock()
        muted=NoticePreference.objects.create(recipient=71,enabled=[])
        for data,mid,uid in ((jump,98,71),(approve,33,71),(jump,98,81)):
            tap(data,mid,uid=uid);bot.edit_message_text.assert_not_awaited()
        muted.delete()
        tap(approve,98);tap(approve,99);tap(approve,33,kind='group')
        bot.edit_message_text.assert_not_awaited()
        self.product.refresh_from_db();self.assertEqual(self.product.price,1000)
        # A newer quote while the archive/approval card is open must not be substituted.
        self.rows[0]['price']=1200
        newer=PriceReviewBatch.objects.get(pk=self._due()['review_batch'])
        tap(jump,98);bot.edit_message_text.assert_not_awaited()
        self.assertIn('دیگر معتبر نیست',bot.send_message.await_args.kwargs['text'])
        tap(approve,33)
        self.assertNotIn(':approve',str(markup()));self.assertFalse(Audit.objects.filter(action='source.price.apply').exists())
        self.assertIn('قابل تأیید نیست',bot.edit_message_text.await_args.kwargs['text'])
        self.assertIn('۱ پیشنهاد قیمت در انتظار تأیید',telegram_digest(newer.pk)['text'])

    @override_settings(BOT_CONFIG={'telegram':{'admin_ids':[71,72]}})
    def test_mixed_report_only_pushes_and_can_bulk_approve_new_quote_not_unrelated_pending(self):
        import csv,io
        from .models import NoticePreference,OperationNotice,OrderDelivery,ChatEmailDelivery,PriceReviewBatch
        from .telegram_reviews import telegram_digest,telegram_action
        from .review_queue import email_sheet
        NoticePreference.objects.create(recipient=72,enabled=[],chat_email='dry-run@example.com',email_topics=['price_review'])
        p=Product.objects.create(name='Other plan',price=700,category=self.category)
        SourceProduct.objects.create(product_id=p.pk,source='premstore',external_id='12',last_price=700,available=True)
        self.rows[0]['name']='Original supplier plan'
        self.rows.append(dict(self.rows[0],external_id='12',name='Other plan',price=700))
        first=self.fetch()['review_batch'];self.link.refresh_from_db();stamp=self.link.observed_at
        notices=OperationNotice.objects.filter(topic='price_review')
        self.assertEqual(notices.count(),1)
        self.assertEqual(self._due(),{'skipped':True,'unchanged_catalog':True})
        self.rows[1].update(price=800)
        second=self._due()['review_batch']
        self.link.refresh_from_db();self.assertEqual(self.link.observed_at,stamp)
        msg=telegram_digest(second)
        self.assertNotIn('Original supplier plan',msg['text'])
        current=PriceReviewBatch.objects.get(pk=second).items.get(product_id=p.pk)
        self.assertIn(f'pr:{second}:1:detailp:{current.pk}',str(msg['reply_markup']))
        self.assertEqual([r[0] for r in list(csv.reader(io.StringIO(email_sheet(second,notified_only=True)[1])))[1:]],['Other plan'])
        self.assertEqual(list(OrderDelivery.objects.filter(operation__reference=str(second)).values_list('recipient',flat=True)),[71])
        self.assertEqual(list(ChatEmailDelivery.objects.filter(operation__reference=str(second)).values_list('recipient',flat=True)),[72])
        OrderDelivery.objects.filter(operation__reference=str(second)).update(state='sent',message_id=52)
        telegram_action(71,71,'private',52,f'pr:{second}:1:all:0')
        self.link.refresh_from_db();p.refresh_from_db();self.product.refresh_from_db()
        self.assertEqual((p.price,self.link.proposed_price,self.product.price),(800,1100,1000))
        # Age, applied state, a manual check and a still-open proposal are NOT changes.
        SourceProduct.objects.filter(pk=self.link.pk).update(observed_at=timezone.now()-timedelta(days=2))
        quiet=PriceReviewBatch.objects.get(pk=self._due()['review_batch']);self.assertEqual(quiet.kind,'refresh')
        self.assertEqual(self.fetch()['new_changes'],0)
        self.assertEqual(set(notices.values_list('reference',flat=True)),{str(first),str(second)})

    @override_settings(BOT_CONFIG={'telegram':{'admin_ids':[71]}})
    def test_multi_field_delta_is_one_notice_with_before_after_on_web_private_bot_and_csv(self):
        from .models import OperationNotice,PriceReviewBatch
        from .review_queue import email_sheet
        from .telegram_reviews import requested_changes,telegram_digest
        self._tools_staff('view_product','view_sourceproduct')
        self.rows[0].update(name='Old title',price=1000,min_order=1,max_order=2,url='/product/old/',
            category='Games',description='old notes',plan_name='Basic',public_details={'purchasable':True})
        self.fetch();notices=OperationNotice.objects.filter(topic='price_review');self.assertFalse(notices.exists())
        self.rows[0].update(name='<New plan>',price=1255,price_per=1000,min_order=3,max_order=6,available=False,
            url='/product/new/',category='Apps',description='new notes',plan_name='Annual',public_details={'purchasable':False})
        result=self._due();self.assertEqual((result['changes'],result['new_changes'],result['applied']),(1,1,0))
        batch=PriceReviewBatch.objects.get(pk=result['review_batch']);e=batch.changes.get()
        page=self.client.get(f'/admin/prices/reviews/{batch.pk}/')
        msg=requested_changes(71,f'cd:{batch.pk}:1:{e.pk}')['text']
        csv=email_sheet(batch.pk,notified_only=True)[1]
        for old,new in [('Old title','<New plan>'),('Games','Apps'),('old notes','new notes'),('Basic','Annual'),
                        ('هر ۱ عدد','هر ۱٬۰۰۰ عدد'),('۱٬۰۰۰ تومان','۱٬۲۵۵ تومان'),('موجود','ناموجود')]:
            for t in (old,new):
                display=t.replace('<','&lt;').replace('>','&gt;')
                self.assertContains(page,display);self.assertIn(display,msg);self.assertIn(t,csv)
        self.assertIn('حداقل سفارش',msg);self.assertIn('حداکثر سفارش',msg);self.assertIn('لینک پلن',msg)
        digest=telegram_digest(batch.pk)
        self.assertNotIn(':approveh:',str(digest))
        self.assertIn('&lt;New plan&gt;',digest['text'])
        self.assertIn('قیمت قبلی: ۱٬۰۰۰ تومان · هر ۱ عدد',digest['text'])
        self.assertIn('قیمت جدید: <b>۱٬۲۵۵ تومان · هر ۱٬۰۰۰ عدد</b>',digest['text'])
        self.assertNotIn('افزایش:',digest['text'])
        self.assertIn('تغییر موجودی',digest['text'])
        self.assertEqual(notices.count(),1)
        # Out of stock -> absent -> returned -> available are distinct events.
        saved=self.rows.pop();self.rows.append(dict(saved,external_id='99',name='Other',available=True))
        removed=PriceReviewBatch.objects.get(pk=self._due()['review_batch'])
        self.assertEqual(removed.changes.get(external_id='11').kind,'removed')
        self.rows.append(saved)
        added=PriceReviewBatch.objects.get(pk=self._due()['review_batch'])
        self.assertEqual(added.changes.get(external_id='11').kind,'added')
        saved['available']=True
        stock=PriceReviewBatch.objects.get(pk=self._due()['review_batch']).changes.get()
        self.assertEqual(stock.field_rows,[('موجودی','ناموجود','موجود')])
        self.assertEqual(self.fetch()['new_changes'],0)

    def test_old_snapshot_is_enriched_silently_but_real_limits_and_basis_changes_are_reported(self):
        from .models import SupplierCatalogSnapshot,OperationNotice,PriceReviewBatch
        self.rows[0].update(name='Test plan',price=1000,min_order=1,max_order=100,url='/product/test/',description='First description')
        old=['Test plan',1000,1,True,'https://premstore.ir/product/test/']
        SupplierCatalogSnapshot.objects.create(source='premstore',entries={'11':old})
        self.assertEqual(self._due()['new_changes'],0)
        self.assertFalse(OperationNotice.objects.filter(topic='price_review').exists())
        self.rows[0].update(min_order=20,max_order=30)
        e=PriceReviewBatch.objects.get(pk=self._due()['review_batch']).changes.get()
        self.assertEqual(e.delta['fields'],{'minimum':[1,20],'maximum':[100,30]})
        self.rows[0]['price_per']=1000
        e=PriceReviewBatch.objects.get(pk=self._due()['review_batch']).changes.get()
        self.assertEqual((e.kind,e.field_rows),('basis',[('قیمت به‌ازای','هر ۱ عدد','هر ۱٬۰۰۰ عدد')]))

    def test_digest_highlights_arrivals_without_listing_or_approving_other_changes(self):
        from .models import PriceReviewBatch
        from .telegram_reviews import telegram_digest,change_cards
        self.rows[0].update(name='Original',price=1000,public_details={'eta':'slow'})
        self.fetch()
        self.rows[0].update(public_details={'eta':'fast'})
        self.rows.append(dict(self.rows[0],external_id='22',name='<New & distinct>',price=300))
        pk=self._due()['review_batch'];msg=telegram_digest(pk)
        self.assertIn('محصول جدید: ۱',msg['text']);self.assertIn('تغییر زمان تکمیل: ۱',msg['text'])
        self.assertNotIn('منتظر تأیید',msg['text']);self.assertNotIn(':pending:',str(msg['reply_markup']))
        self.assertLessEqual(len(msg['text'].splitlines()),3)
        batch=PriceReviewBatch.objects.get(pk=pk);arrival=batch.changes.get(external_id='22')
        self.assertIn('&lt;New &amp; distinct&gt;',change_cards(batch,1,arrival.pk,alerts=True)['text'])

    def test_digest_keeps_effective_price_separate_from_list_price_and_merchant_markup(self):
        from .telegram_reviews import telegram_digest
        self.product.product_profit_percent=20;self.product.save(update_fields=['product_profit_percent'])
        self.rows[0].update(price=1000,public_details={'regular_price':'1600','sale_price':'1000'})
        self.fetch()
        self.rows[0]['public_details']['regular_price']='1500'
        info=telegram_digest(self._due()['review_batch'])
        self.assertIn('قیمت عادی منبع · هر ۱ عدد\nقیمت قبلی: ۱٬۶۰۰ تومان\nقیمت جدید: <b>۱٬۵۰۰ تومان</b>',info['text'])
        self.assertIn('کاهش: ۱۰۰ تومان',info['text'])
        self.assertNotIn('فروش پیشنهادی',info['text']);self.assertNotIn(':detailp:',str(info))
        self.rows[0].update(price=1100,public_details={'regular_price':'1500','sale_price':'1100'})
        msg=telegram_digest(self._due()['review_batch'])
        self.assertIn('قیمت قبلی: ۱٬۰۰۰ تومان\nقیمت جدید: <b>۱٬۱۰۰ تومان</b>',msg['text'])
        self.assertIn('فروش قبلی: ۱٬۲۰۰ تومان\nفروش پیشنهادی: <b>۱٬۳۲۰ تومان</b>',msg['text'])
        self.product.refresh_from_db();self.assertEqual(self.product.price,1000)

    def test_target_then_full_deduplicates_the_push_not_the_full_feed_history_and_detects_reversions(self):
        from .models import OperationNotice,PriceReviewBatch,SupplierCatalogSnapshot
        from .catalog_changes import field_rows
        def targeted():
            with patch('portal.price_sync.fetch_catalogue',return_value=self.rows):
                return sync_source('premstore',link_ids=[self.link.pk])
        self.rows[0]['price']=1000;self.fetch()
        self.rows[0]['price']=1200
        self.assertEqual(targeted()['new_changes'],1);self.assertEqual(targeted()['new_changes'],0)
        self.assertEqual(SupplierCatalogSnapshot.objects.get(pk='premstore').entries['11'][1],1000)
        r=self._due();self.assertEqual((r['changes'],r['new_changes']),(1,0))
        self.assertEqual(PriceReviewBatch.objects.get(pk=r['review_batch']).changes.get().before,1000)
        self.rows[0]['price']=1500;targeted()
        self.rows[0]['price']=1600
        e=PriceReviewBatch.objects.get(pk=self._due()['review_batch']).changes.get()
        self.assertEqual(e.before,1200);self.assertEqual(field_rows(e,alert=True),[('قیمت منبع','۱٬۵۰۰ تومان','۱٬۶۰۰ تومان')])
        self.rows[0]['price']=1100;targeted();self.rows[0]['price']=1600
        self.assertEqual(self._due()['new_changes'],1)
        self.assertEqual(OperationNotice.objects.filter(topic='price_review').count(),5)
        self.assertEqual(self.fetch()['new_changes'],0)

    @override_settings(BOT_CONFIG={'telegram':{'admin_ids':[71]}})
    def test_intermediate_quote_and_return_to_baseline_are_distinct_in_all_report_channels(self):
        from .models import PriceReviewBatch,OperationNotice
        from .telegram_reviews import delta_amount,telegram_digest
        from .review_queue import email_sheet
        from .chat_notices import email_content
        from types import SimpleNamespace
        import csv,io
        self._tools_staff('view_product','view_sourceproduct')
        def target():
            with patch('portal.price_sync.fetch_catalogue',return_value=self.rows):
                return sync_source('premstore',link_ids=[self.link.pk])
        self.rows[0].update(price=1000,name='A');self.fetch()
        self.rows[0]['price']=1700;target()
        self.rows[0]['price']=1000
        b=PriceReviewBatch.objects.get(pk=self._due()['review_batch']);e=b.changes.get()
        self.assertEqual((e.before,e.after),(1000,1000));self.assertIn('۱٬۷۰۰ تومان',delta_amount(e,alert=True))
        page=self.client.get(f'/admin/prices/reviews/{b.pk}/')
        self.assertContains(page,'وضعیت این شناسه با فهرست کامل قبلی یکسان است')
        text=telegram_digest(b.pk)['text']
        self.assertIn('قیمت قبلی: ۱٬۷۰۰ تومان\nقیمت جدید: <b>۱٬۰۰۰ تومان</b>',text)
        self.assertIn('کاهش: ۷۰۰ تومان',text)
        self.rows[0]['price']=2100;target();self.rows=[dict(self.rows[0],external_id='12',price=300)]
        b=PriceReviewBatch.objects.get(pk=self._due()['review_batch']);e=b.changes.get(external_id='11')
        self.assertIn('۲٬۱۰۰ تومان',delta_amount(e,alert=True));self.assertIn('۱٬۰۰۰ تومان',delta_amount(e))
        # The two price columns explicitly labelled as full-feed history must
        # still reflect the last complete scan, not the targeted observation.
        header,*rows=csv.reader(io.StringIO(email_sheet(b.pk,notified_only=True)[1]))
        row=next(r for r in rows if r[header.index('شناسهٔ منبع')]=='11')
        self.assertEqual((row[header.index('قیمت قبلی منبع')],row[header.index('قیمت در فهرست کامل قبلی')]),('2100','1000'))
        op=OperationNotice.objects.get(topic='price_review',reference=b.pk)
        body,_,_=email_content(SimpleNamespace(message_id=None,event_id=None,operation=op))
        self.assertIn('آخرین قیمت منبع: ۲٬۱۰۰ تومان',body)
        self.assertEqual(self._due()['unchanged_catalog'],True)

    @override_settings(BOT_CONFIG={'telegram':{'admin_ids':[71]}})
    def test_sent_digest_web_editor_and_mail_keep_identity_approval_scope_and_equal_price_fields(self):
        import csv,io
        from urllib.parse import parse_qs,urlsplit
        from types import SimpleNamespace
        from .models import PriceReviewBatch,ProductSaleOverride,OperationNotice
        from .telegram_reviews import telegram_digest,detail_card
        from .review_queue import email_sheet,live_pending
        from .chat_notices import email_content
        root='/admin/prices/reviews/'
        self.rows[0].update(price=1000,name='برند',public_details={'regular_price':'1000','sale_price':'1000','eta':'اول'})
        self.fetch()
        self.rows[0].update(price=1200,public_details={'regular_price':'1200','sale_price':'1200','eta':'اول'})
        b=PriceReviewBatch.objects.get(pk=self._due()['review_batch']);i=b.items.get()
        msg=telegram_digest(b.pk)
        self.assertIn('پریم‌استور',msg['text']);self.assertEqual(msg['text'].count('۱٬۲۰۰ تومان'),1)
        self.assertIn('قیمت منبع · هر ۱ عدد\nقیمت قبلی: ۱٬۰۰۰ تومان\nقیمت جدید: <b>۱٬۲۰۰ تومان</b>',msg['text'])
        self.assertIn('افزایش: ۲۰۰ تومان',msg['text'])
        self.assertNotIn('قیمت حراج',msg['text'])
        def dest(button):
            u=urlsplit(button['url']);self.assertEqual((u.scheme,u.netloc,u.path),('https','dawnpanel.ir','/login/'))
            return parse_qs(u.query)['next'][0]
        web=next(k for row in detail_card(b,i.pk,1,False)['reply_markup']['inline_keyboard'] for k in row if k['text']=='ویرایش قیمت در سایت')
        self.assertEqual(dest(web),f'{root}{b.pk}/?item={i.pk}#edit-item-{i.pk}')
        from django.test import Client
        browser=Client();browser.get('/login/',{'next':dest(web)});self.assertEqual(browser.session['login_return'],dest(web))
        self._tools_staff('change_sourceproduct','change_product')
        logged=self.client.get('/login/',{'next':dest(web)})
        self.assertEqual(logged.url,dest(web))
        self.assertContains(self.client.get(logged.url.split('#')[0]),f'id="edit-item-{i.pk}"')
        # The link still knows about a proposal, but the merchant changed its
        # fixed sale after the scan; the count and all read views must agree.
        ProductSaleOverride.objects.create(product=self.product,units=1,amount=1425)
        self.assertFalse(live_pending(b).exists())
        self.assertNotIn(':detailp:',str(telegram_digest(b.pk)))
        self.assertNotIn(':approvea:',str(detail_card(b,i.pk,1,False)))
        header,row=csv.reader(io.StringIO(email_sheet(b.pk,notified_only=True)[1]))
        self.assertEqual(row[header.index('وضعیت')],'گزارش قدیمی')
        self.assertEqual(row[header.index('پیشنهاد تازه هنگام ثبت اعلان')],'بله')
        self.rows[0]['public_details']['eta']='دوم';b=PriceReviewBatch.objects.get(pk=self._due()['review_batch'])
        msg=telegram_digest(b.pk);self.assertIn('تغییر زمان تکمیل',msg['text'])
        self.assertNotIn(':detailp:',str(msg))
        header,row=csv.reader(io.StringIO(email_sheet(b.pk,notified_only=True)[1]))
        self.assertEqual(row[header.index('پیشنهاد تازه هنگام ثبت اعلان')],'خیر')
        op=OperationNotice.objects.get(reference=str(b.pk),topic='price_review')
        body,link,_=email_content(SimpleNamespace(message_id=None,event_id=None,operation=op))
        self.assertIn('زمان تقریبی تکمیل',body);self.assertIn('#11',body);self.assertEqual(dest({'url':link}),f'{root}{b.pk}/')

    def test_archived_equal_amounts_do_not_assume_the_previous_supplier_pack(self):
        import csv,io
        from .models import PriceReviewBatch
        from .telegram_reviews import detail_card
        from .review_queue import email_sheet
        self.rows[0]['price']=self.link.last_price
        b=PriceReviewBatch.objects.get(pk=self.fetch()['review_batch']);i=b.items.get()
        b.items.update(previous_units=None,feed_units=None,sale_units=None)
        card=detail_card(b,i.pk,1,False)
        self.assertIn('مبنای قبلی ثبت نشده',card['text'])
        self.assertNotIn('بدون تغییر: ',card['text'])
        header,row=csv.reader(io.StringIO(email_sheet(b.pk)[1]))
        self.assertEqual(row[header.index('مبنای قبلی منبع')],'')

    @override_settings(BOT_CONFIG={'telegram':{'admin_ids':[71,81]}})
    def test_quiet_private_recheck_edits_the_message_and_only_the_requester_can_act_on_it(self):
        from .models import PriceReviewBatch,OrderDelivery,OperationNotice
        from .telegram_reviews import locate_review,telegram_action
        from django.core.exceptions import PermissionDenied
        b=PriceReviewBatch.objects.get(pk=self.fetch()['review_batch']);i=b.items.get()
        OrderDelivery.objects.filter(operation__reference=str(b.pk)).update(state='sent',message_id=45)
        with patch('portal.price_sync.fetch_catalogue',return_value=self.rows):
            card=telegram_action(71,71,'private',45,f'pr:{b.pk}:1:recheckh:{i.pk}')
        self.assertIn('منبع تغییری نکرده است',card['text'])
        self.assertEqual(OperationNotice.objects.filter(topic='price_review').count(),1)
        cb=next(k['callback_data'] for row in card['reply_markup']['inline_keyboard'] for k in row if ':approve' in k.get('callback_data',''))
        reply=PriceReviewBatch.objects.get(kind='recheck')
        jump=f'cr:{reply.pk}:{reply.items.get().pk}'
        self.assertEqual(locate_review(71,71,'private',jump),(45,f'pr:{reply.pk}:1:detailp:{reply.items.get().pk}'))
        with self.assertRaises(PermissionDenied):locate_review(81,81,'private',jump)
        for args in [(81,81,'private',45),(71,71,'private',46),(71,-100,'supergroup',45)]:
            with self.assertRaises(PermissionDenied):telegram_action(*args,cb)
        self.assertIn('تأیید شد',telegram_action(71,71,'private',45,cb)['text'])

    def test_legacy_automatic_setting_cannot_write_a_price(self):
        self.config.enabled=True
        self.config.require_approval=False
        self.config.save()
        self.assertEqual(self.fetch()['applied'],0)
        self.assertFalse(apply_proposal(self.link.pk,automatic=True))
        self.rows[0]['price']=2000
        self.fetch()
        self.product.refresh_from_db()
        self.link.refresh_from_db()
        self.assertEqual(self.product.price,1000)
        self.assertEqual(self.link.review_status,'pending')

    def test_scheduler_respects_enabled_interval_and_lease(self):
        with patch('portal.price_sync.fetch_catalogue') as fetcher:
            self.assertTrue(sync_source('premstore',due_only=True)['skipped'])
            fetcher.assert_not_called()
        self.config.enabled=True
        self.config.last_attempt=timezone.now()
        self.config.save()
        with patch('portal.price_sync.fetch_catalogue') as fetcher:
            self.assertTrue(sync_source('premstore',due_only=True)['skipped'])
            fetcher.assert_not_called()
        self.config.running_until=timezone.now()+timedelta(minutes=10)
        self.config.save()
        with self.assertRaises(BusinessError):self.fetch()

    def test_failure_preserves_price_and_releases_lease(self):
        with patch('portal.price_sync.fetch_catalogue',side_effect=SupplierError('test')):
            with self.assertRaises(SupplierError):sync_source('premstore')
        self.product.refresh_from_db()
        self.config.refresh_from_db()
        self.assertEqual(self.product.price,1000)
        self.assertIsNone(self.config.running_until)
        self.assertTrue(self.config.last_error)

    def test_unavailable_or_missing_item_never_applies(self):
        self.rows[0]['available']=False
        self.fetch()
        with self.assertRaises(BusinessError):apply_proposal(self.link.pk)
        self.product.refresh_from_db()
        self.assertEqual(self.product.price,1000)
        self.assertFalse(public_products().filter(pk=self.product.pk).exists())

    def test_stale_or_changed_proposal_rejected(self):
        self.fetch()
        self.link.refresh_from_db()
        old=self.link.observed_at-timedelta(seconds=1)
        with self.assertRaises(BusinessError):apply_proposal(self.link.pk,expected_observed_at=old)
        SourceProduct.objects.filter(pk=self.link.pk).update(observed_at=timezone.now()-timedelta(days=2))
        with self.assertRaises(BusinessError):apply_proposal(self.link.pk)

    def test_currency_and_unit_mismatch_never_apply(self):
        Product.objects.filter(pk=self.product.pk).update(price_per=1000)
        self.fetch()
        self.link.refresh_from_db()
        self.assertEqual(self.link.review_status,'conflict')
        with self.assertRaises(BusinessError):apply_proposal(self.link.pk)

    def test_rejection_persists_until_source_changes(self):
        self.fetch()
        reject_proposal(self.link.pk)
        self.fetch()
        self.link.refresh_from_db()
        self.assertEqual(self.link.review_status,'rejected')
        self.rows[0]['price']=1200
        self.fetch()
        self.link.refresh_from_db()
        self.assertEqual(self.link.review_status,'pending')

    def test_disable_individual_product(self):
        self.link.sync_enabled=False
        self.link.save()
        self.fetch()
        self.link.refresh_from_db()
        self.assertIsNone(self.link.proposed_price)

    @override_settings(BOT_CONFIG={'telegram':{'admin_ids':[71]}})
    def test_frozen_report_markup_paging_and_safe_telegram_bulk_across_pages(self):
        from django.core.exceptions import PermissionDenied
        from .models import PriceReviewBatch,OrderDelivery,OperationNotice
        from .review_queue import email_sheet
        from .telegram_reviews import telegram_action,telegram_digest
        self._tools_staff('change_product','change_sourceproduct')
        for i in range(14):
            p=Product.objects.create(name=f'پلن {i}',category=self.category,price=1000)
            SourceProduct.objects.create(product_id=p.pk,source='premstore',external_id=str(i+30),last_price=900)
            self.rows.append({'external_id':str(i+30),'price':1300,'price_per':1,'available':True})
        result=self.fetch();batch=PriceReviewBatch.objects.get(pk=result['review_batch']);url=f'/admin/prices/reviews/{batch.pk}/'
        item=batch.items.get(link=self.link);self.assertEqual((item.previous,item.observed,item.base),(1000,1100,1000))
        filename,content,mime=email_sheet(batch.pk)
        self.assertEqual(mime,'text/csv');self.assertEqual(len(content.splitlines()),16);self.assertIn('1000,1100',content)
        self.assertIn('تغییر منبع',content)
        self.assertEqual(len(self.client.get(url).context['items']),12);self.assertEqual(len(self.client.get(url,{'page':2}).context['items']),3)
        self.client.post(url,{'decision':'one','item':item.pk,'markup':'۲۵'})
        self.product.refresh_from_db();self.assertEqual((self.product.price,self.product.product_profit_percent),(1100,25))
        changed=batch.items.exclude(pk=item.pk).first();Product.objects.filter(pk=changed.product_id).update(price=1800)
        op=OperationNotice.objects.get(topic='price_review');self.assertEqual(OrderDelivery.objects.filter(operation=op,recipient=71).update(state='sent',message_id=12),1)
        cb=lambda a:f'pr:{batch.pk}:1:{a}:0'
        for args in [(81,81,'private',12),(71,-1000,'supergroup',12),(71,71,'private',13)]:
            with self.assertRaises(PermissionDenied):telegram_action(*args,cb('all'))
        args=(71,71,'private',12)
        self.assertIn('تمام صفحه‌ها',telegram_action(*args,cb('ask'))['text']);self.assertEqual(batch.items.filter(decision='applied').count(),1)
        digest=telegram_digest(batch.pk)
        self.assertEqual(digest['parse_mode'],'HTML')
        self.assertEqual(digest['text'].count('قیمت قبلی:'),2)
        self.assertIn('۱۳ محصول دیگر',digest['text'])
        self.assertLessEqual(len(digest['text'].splitlines()),20)
        self.assertLessEqual(sum(map(len,digest['reply_markup']['inline_keyboard'])),4)
        self.assertNotIn(':all:',str(digest));self.assertNotIn(':ask:',str(digest))
        index=telegram_action(*args,cb('pending'))
        self.assertIn('از ۲',index['text'])
        def shown(payload):
            return [b['callback_data'] for row in payload['reply_markup']['inline_keyboard'] for b in row
                    if ':detailp:' in b.get('callback_data','')]
        first=shown(index)
        second=shown(telegram_action(*args,f'pr:{batch.pk}:2:pending:0'))
        self.assertEqual((len(first),len(second)),(10,3))
        self.assertFalse({b.rsplit(':',1)[1] for b in first} & {b.rsplit(':',1)[1] for b in second})
        self.assertIn(cb('ask'),str(index['reply_markup']))
        entry=index['reply_markup']['inline_keyboard'][0][0]
        card=telegram_action(*args,entry['callback_data'])
        self.assertIn('قیمت منبع',card['text']);self.assertIn('تومان',card['text'])
        self.assertIn('صفحهٔ ۲',telegram_action(*args,f'pr:{batch.pk}:2:page:0')['text'])
        self.assertEqual(batch.items.filter(decision='applied').count(),1)
        telegram_action(*args,cb('all'));telegram_action(*args,cb('all'))
        self.assertEqual(batch.items.filter(decision='applied').count(),14)
        self.assertEqual(batch.items.get(pk=changed.pk).decision,'stale')
        self.assertEqual(Product.objects.get(pk=changed.product_id).price,1800)

    def test_exact_pack_amount_preserves_supplier_basis_and_survives_another_review(self):
        from .models import PriceReviewItem,ProductSaleOverride,ProductTax
        from .pricing import pricing_for
        self._tools_staff('change_product','change_sourceproduct')
        self.rows[0].update(price=4_880_000,price_per=1000)
        Product.objects.filter(pk=self.product.pk).update(price=4_560_000,price_per=1000,product_profit_percent=20)
        ProductTax.objects.create(product=self.product,percent=10)
        def review():
            result=self.fetch();i=PriceReviewItem.objects.get(batch_id=result['review_batch']);return i,f'/admin/prices/reviews/{i.batch_id}/'
        i,url=review();self.assertContains(self.client.get(url),'name="sale_price"')
        form={'decision':'fixed','item':i.pk}
        for invalid in ['۱۲,۳','99.5','۰','-30','۱۰۰٬۰۰۰٬۰۰۰٬۰۰۱']:
            self.client.post(url,{**form,'sale_price':invalid})
            self.assertFalse(ProductSaleOverride.objects.exists())
        self.client.post(url,{**form,'sale_price':'۵٬۰۰۰٬۰۰۱'})
        self.product.refresh_from_db();i.refresh_from_db();self.link.refresh_from_db()
        self.assertEqual((self.product.price,self.product.product_profit_percent,self.link.last_price),(4_880_000,20,4_880_000))
        self.assertEqual((self.product.fixed_sale,i.final_sale,pricing_for(self.product).pack),(5_000_001,5_000_001,5_000_001))
        self.assertEqual(pricing_for(self.product).quote(1000).total,5_500_002)
        self.rows[0]['price']=4_900_000;j,url=review();self.assertEqual(j.fixed_before,5_000_001)
        self.client.post(url,{'decision':'all'})
        self.product.refresh_from_db();self.assertEqual((self.product.price,pricing_for(self.product).pack),(4_900_000,5_000_001))
        k,url=review()
        self.client.post(url,{'decision':'one','item':k.pk,'markup':'۲۰'})
        self.product.refresh_from_db();self.assertIsNone(self.product.fixed_sale);self.assertEqual(pricing_for(self.product).pack,5_880_000)

    def _report_with_additions(self):
        from .models import PriceReviewBatch
        first=self.fetch()['review_batch']  # an earlier pending price, not a new product
        for k in ('22','23'):
            self.rows.append(dict(external_id=k,name='New plan '+k,price=75000,price_per=1000,min_order=5,
                max_order=500,available=True,category='New category' if k=='23' else self.category.name,
                platform='other',description='Supplier terms',plan_name='Annual',family_name='Plan',
                url='/product/family/',item_url='/product/family/?attribute_plan='+k))
        b=PriceReviewBatch.objects.get(pk=self.fetch()['review_batch'])
        return f'/admin/prices/reviews/{b.pk}/',first

    def test_report_addition_approves_one_inactive_draft_and_never_reprices_the_pending_backlog(self):
        from .models import Audit
        from django.test import Client
        staff=self._tools_staff('change_sourceproduct','change_product','add_product','add_category')
        url,first=self._report_with_additions();page=self.client.get(url)
        self.assertContains(page,'value="add_draft"',count=2)
        self.assertNotContains(page,'value="confirm_all"');self.assertNotContains(page,'value="approve"')
        self.assertContains(self.client.get(url,{'show':'pending'}),'value="approve"',count=1)
        e=next(e for e in page.context['unlinked'] if e.external_id=='23')
        form={'event':e.pk,'stamp':e.draft_stamp,'decision':'add_draft','price':1,'show_on_website':'1'}
        secure=Client(enforce_csrf_checks=True);secure.force_login(staff)
        self.assertEqual(secure.post(url,form).status_code,403)
        self.assertEqual(self.client.post(f'/admin/prices/reviews/{first}/',form).status_code,404)
        self.assertEqual(self.client.post(url,form).status_code,302)
        self.assertEqual(self.client.post(url,form).status_code,302)
        l=SourceProduct.objects.exclude(pk=self.link.pk).get();p=Product.objects.get(pk=l.product_id)
        self.assertEqual((l.source,l.external_id,l.last_price,l.feed_units),('premstore','23',75000,1000))
        self.assertEqual((p.price,p.price_per,p.min_order,p.max_order,p.category.name,p.visual.plan_name),
                         (75000,1000,5,500,'New category','Annual'))
        self.assertEqual((p.is_active,p.show_on_website,p.show_on_telegram),(False,False,False))
        self.assertEqual((l.source_url,l.item_url),('https://premstore.ir/product/family/','https://premstore.ir/product/family/?attribute_plan=23'))
        self.assertEqual(Audit.objects.get(action='source.draft.add').actor,staff)
        follow=self.client.get(url);self.assertContains(follow,'value="add_draft"',count=1)
        self.assertContains(follow,f'/admin/portal/product/{p.pk}/change/')
        self.link.refresh_from_db();self.product.refresh_from_db()
        self.assertEqual((self.product.price,self.link.proposed_price,self.link.review_status),(1000,1100,'pending'))

    def test_draft_reuses_unique_whitespace_match_but_not_ambiguous_or_out_of_scope_category(self):
        from django.contrib import admin
        self._tools_staff('change_sourceproduct','change_product','add_product','add_category')
        original=Category.objects.create(name='New  category')
        Category.objects.create(name='New category ⭐')
        url,_=self._report_with_additions()
        def candidate():
            return next(e for e in self.client.get(url).context['unlinked'] if e.external_id=='23')
        e=candidate();self.assertFalse(e.new_category)
        form={'event':e.pk,'stamp':e.draft_stamp,'decision':'add_draft'}
        # A match that becomes ambiguous or leaves staff scope after preview
        # must not silently select a category or create another on submit.
        collision=Category.objects.create(name='New\tcategory')
        self.assertIn('چند دسته',candidate().draft_note)
        self.client.post(url,form);self.assertFalse(SourceProduct.objects.filter(external_id='23').exists())
        collision.delete()
        with patch.object(admin.site.get_model_admin(Category),'get_queryset',return_value=Category.objects.exclude(pk=original.pk)):
            self.assertIn('دسترسی',candidate().draft_note)
            self.client.post(url,form);self.assertFalse(SourceProduct.objects.filter(external_id='23').exists())
        n=Category.objects.count()
        self.assertEqual(self.client.post(url,form).status_code,302)
        p=Product.objects.get(pk=SourceProduct.objects.get(external_id='23').product_id)
        self.assertEqual((p.category_id,Category.objects.count(),p.is_active),(original.pk,n,False))

    def test_add_draft_needs_valid_actor_offer_and_permissions_at_submission(self):
        from .models import SupplierCatalogSnapshot
        staff=self._tools_staff('change_sourceproduct','change_product','add_product')  # cannot create new categories
        url,_=self._report_with_additions()
        page=self.client.get(url);self.assertContains(page,'value="add_draft"',count=1);self.assertContains(page,'مجوز افزودن دسته‌بندی')
        e,other=page.context['unlinked']
        form={'decision':'add_draft','event':e.pk,'stamp':e.draft_stamp}
        self.client.post(url,{**form,'event':other.pk});self.assertEqual(Product.objects.count(),1)
        s=SupplierCatalogSnapshot.objects.get(pk='premstore');s.entries['22'][1]+=1;s.save()
        self.client.post(url,form);self.assertEqual(Product.objects.count(),1)
        fresh=self.client.get(url,{'event':e.pk}).context['unlinked'][0];form['stamp']=fresh.draft_stamp
        staff.user_permissions.remove(Permission.objects.get(codename='add_product',content_type__app_label='portal'))
        self.assertEqual(self.client.post(url,form).status_code,404)
        self.assertNotContains(self.client.get(url),'value="add_draft"')
        staff.user_permissions.add(Permission.objects.get(codename='add_product',content_type__app_label='portal'))
        self.config.last_success=timezone.now()-timedelta(days=2);self.config.save(update_fields=['last_success'])
        self.client.post(url,form);self.assertNotContains(self.client.get(url),'value="add_draft"')
        self.config.last_success=timezone.now();self.config.save(update_fields=['last_success'])
        s.entries.pop('22');s.save()
        self.client.post(url,form);self.assertEqual(Product.objects.count(),1)

    def test_report_plain_approve_is_item_bound_preserves_mode_and_fails_closed_on_a_stale_item(self):
        from .models import Audit,PriceReviewBatch,ProductSaleOverride
        self._tools_staff('change_product','change_sourceproduct')
        ProductSaleOverride.objects.create(product=self.product,amount=7333,units=1)
        other=Product.objects.create(category=self.category,name='Plan B',price=500,product_profit_percent=25)
        l=SourceProduct.objects.create(source='premstore',external_id='22',product_id=other.pk,last_price=500)
        self.rows.append(dict(self.rows[0],external_id='22',price=600))
        b=PriceReviewBatch.objects.get(pk=self.fetch()['review_batch']);i=b.items.get(link=self.link);j=b.items.get(link=l)
        url=f'/admin/prices/reviews/{b.pk}/';form={'decision':'approve','item':i.pk,'sale_price':'123','markup':'60'}
        self.assertContains(self.client.get(url),'value="approve"',count=2)
        self.assertEqual(self.client.post(url,{'decision':'approve'}).status_code,404)
        self.assertEqual(self.client.post(url,{**form,'item':[i.pk,j.pk]}).status_code,404)
        self.client.post(url,form);self.client.post(url,form)
        self.product.refresh_from_db();other.refresh_from_db();i.refresh_from_db();j.refresh_from_db()
        self.assertEqual((self.product.price,self.product.fixed_sale,i.decision,i.final_sale),(1100,7333,'applied',7333))
        self.assertEqual((other.price,j.decision),(500,''))
        Product.objects.filter(pk=other.pk).update(price=550)
        self.client.post(url,{'decision':'approve','item':j.pk});other.refresh_from_db();j.refresh_from_db()
        self.assertEqual((other.price,other.product_profit_percent,other.fixed_sale,j.decision),(550,25,None,'stale'))
        self.assertEqual(Audit.objects.filter(action='source.price.apply').count(),1)
        fresh=PriceReviewBatch.objects.get(pk=self.fetch()['review_batch']);j=fresh.items.get(link=l)
        self.client.post(f'/admin/prices/reviews/{fresh.pk}/',{'decision':'approve','item':j.pk})
        other.refresh_from_db();j.refresh_from_db()
        self.assertEqual((other.price,other.product_profit_percent,other.fixed_sale,j.final_sale),(600,25,None,750))

    @skipUnless(connection.vendor=='mysql','Requires real row locking')
    def test_two_draft_approvals_cannot_duplicate_one_offer_or_leave_an_orphan_product(self):
        from django.test import Client
        from .models import Audit
        self._tools_staff('change_product','change_sourceproduct','add_product','add_category')
        url,_=self._report_with_additions()
        event=self.client.get(url).context['unlinked'][1]
        cookies=self.client.cookies['sessionid'].value;gate=Barrier(2,timeout=10)
        def click(_):
            close_old_connections()
            try:
                c=Client();c.cookies['sessionid']=cookies;gate.wait()
                return c.post(url,{'decision':'add_draft','event':event.pk,'stamp':event.draft_stamp}).status_code
            finally:close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:self.assertEqual(list(pool.map(click,range(2))),[302,302])
        self.assertEqual((Product.objects.count(),SourceProduct.objects.count(),Audit.objects.filter(action='source.draft.add').count()),(2,2,1))

    def test_closed_review_links_to_editable_live_price_and_checks_current_revision(self):
        from .models import PriceReviewItem
        self._tools_staff('change_product','change_sourceproduct')
        result=self.fetch();row=PriceReviewItem.objects.get(batch_id=result['review_batch'])
        self.fetch()  # later report replaces this observation
        url=f'/admin/prices/reviews/{row.batch_id}/'
        current=url+f'items/{row.pk}/price/'
        self.assertContains(self.client.get(url),current)
        self.client.post(url,{'decision':'fixed','item':row.pk,'sale_price':'35000'})
        self.product.refresh_from_db();self.assertIsNone(self.product.fixed_sale)
        stamp=self.client.get(current).context['stamp']
        Product.objects.filter(pk=self.product.pk).update(price=900)
        refused=self.client.post(current,{'sale_price':'35000','stamp':stamp})
        self.assertContains(refused,'مهلت فرم')
        self.product.refresh_from_db();self.assertIsNone(self.product.fixed_sale)
        self.client.post(current,{'sale_price':'۳۵٬۰۰۰','stamp':refused.context['stamp']})
        self.product.refresh_from_db();row.refresh_from_db()
        self.assertEqual((self.product.fixed_sale,self.product.price,row.previous,row.final_sale),(35000,900,1000,None))
        self.assertEqual(self.client.post(current,{'sale_price':'35001','stamp':refused.context['stamp']}).status_code,200)
        self.product.refresh_from_db();self.assertEqual(self.product.fixed_sale,35000)

    def test_report_rejects_only_one_price_and_old_reject_cannot_touch_a_new_observation(self):
        from .models import Audit,PriceReviewBatch,ProductSaleOverride
        from django.test import Client
        staff=self._tools_staff('change_sourceproduct','change_product')
        ProductSaleOverride.objects.create(product=self.product,units=1,amount=2750)
        other=Product.objects.create(name='Second plan',price=1000,category=self.category)
        link=SourceProduct.objects.create(source='premstore',external_id='29',product_id=other.pk,last_price=900)
        self.rows.append(dict(self.rows[0],external_id='29',price=1200))
        batch=PriceReviewBatch.objects.get(pk=self.fetch()['review_batch'])
        i=batch.items.get(link=self.link);j=batch.items.get(link=link);url=f'/admin/prices/reviews/{batch.pk}/'
        post={'decision':'reject','item':i.pk}
        secure=Client(enforce_csrf_checks=True);secure.force_login(staff)
        self.assertEqual(secure.post(url,post).status_code,403)
        self.assertEqual(self.client.post(url,{'decision':'reject'}).status_code,404)
        self.assertEqual(self.client.post(url,{**post,'item':[i.pk,j.pk]}).status_code,404)
        self.client.post(url,post);self.client.post(url,post)
        i.refresh_from_db();self.product.refresh_from_db();self.link.refresh_from_db();link.refresh_from_db()
        self.assertEqual((i.decision,self.link.review_status,self.product.price,self.product.fixed_sale,link.review_status),
                         ('rejected','rejected',1000,2750,'pending'))
        self.rows[1]['price']=1400;self.fetch()
        self.client.post(url,{**post,'item':j.pk});j.refresh_from_db();link.refresh_from_db()
        self.assertEqual((j.decision,link.review_status,link.proposed_price),('stale','pending',1400))
        self.assertEqual(Audit.objects.filter(action='source.price.reject').count(),1)

    def test_draft_reject_and_edit_confirm_are_separate_atomic_decisions_with_supplier_evidence_preserved(self):
        from .models import Audit,SourceChange,SupplierCatalogSnapshot
        self._tools_staff('change_product','change_sourceproduct','add_product','add_category')
        url,_=self._report_with_additions()
        a,b=self.client.get(url).context['unlinked']
        reject={'decision':'reject_draft','event':b.pk,'stamp':b.draft_stamp}
        self.client.post(url,{**reject,'stamp':a.draft_stamp});b.refresh_from_db();self.assertEqual(b.draft_decision,'')
        self.client.post(url,reject);self.client.post(url,reject)
        self.client.post(url,{**reject,'decision':'add_draft'});b.refresh_from_db()
        self.assertEqual(b.draft_decision,'rejected');self.assertEqual(Product.objects.count(),1)
        self.assertFalse(Category.objects.filter(name='New category').exists())
        edit={'decision':'edit_draft','event':a.pk,'stamp':a.draft_stamp,'merchant_name':'نام اختصاصی فروشگاه',
              'merchant_description':'متن فروشگاه','sale_price':'۱۲۳٬۴۵۶','price':1,'price_per':1,'show_on_telegram':'1'}
        self.client.post(url,{**edit,'sale_price':'-1'});self.client.post(url,{**edit,'merchant_name':''})
        self.assertFalse(SourceProduct.objects.filter(external_id=a.external_id).exists())
        self.client.post(url,edit);self.client.post(url,edit);self.client.post(url,{**edit,'decision':'reject_draft'})
        l=SourceProduct.objects.get(source=a.source,external_id=a.external_id);p=Product.objects.get(pk=l.product_id)
        self.assertEqual((p.name,p.description,p.price,p.fixed_sale,p.price_per),(edit['merchant_name'],'متن فروشگاه',75000,123456,1000))
        self.assertEqual((p.is_active,p.show_on_website,p.show_on_telegram,l.last_price,l.feed_units),(False,False,False,75000,1000))
        self.assertEqual(SupplierCatalogSnapshot.objects.get(pk=a.source).entries[a.external_id][0],a.label)
        self.assertEqual(SourceChange.objects.get(pk=a.pk).draft_decision,'added')
        self.assertEqual(Audit.objects.filter(action='source.draft.reject').count(),1)
        self.assertEqual(Audit.objects.filter(action='source.draft.add').count(),1)

    @override_settings(BOT_CONFIG={'telegram':{'admin_ids':[71]}})
    def test_telegram_detail_escapes_product_and_confirms_only_the_selected_row(self):
        from .models import OrderDelivery,PriceReviewItem
        from .telegram_reviews import telegram_digest,telegram_action
        self.product.name='<پکیج & آزمایشی>';self.product.save()
        pk=self.fetch()['review_batch'];item=PriceReviewItem.objects.get(batch_id=pk);msg=telegram_digest(pk)
        self.assertNotIn('صفحهٔ ۱',msg['text'])
        OrderDelivery.objects.filter(operation__reference=str(pk),operation__topic='price_review').update(message_id=33,state='sent')
        click=lambda data:telegram_action(71,71,'private',33,data)
        def opening(action):
            return next(b['callback_data'] for row in msg['reply_markup']['inline_keyboard'] for b in row
                        if f':{action}:' in b.get('callback_data',''))
        card=click(opening('detailp'))
        self.assertIn('&lt;پکیج &amp; آزمایشی&gt;',card['text'])
        self.assertIn('فروش پیش از مالیات',card['text'])
        self.assertFalse(item.decision)
        approved=card['reply_markup']['inline_keyboard'][0][0]['callback_data']
        self.assertLessEqual(len(approved.encode()),64)
        self.assertIn('تأیید شد',click(approved)['text'])
        self.assertIn('قبلاً بررسی',click(approved)['text'])
        self.product.refresh_from_db();self.assertEqual(self.product.price,1100)

    @override_settings(BOT_CONFIG={'telegram':{'admin_ids':[71]}})
    def test_compact_digest_opens_review_before_a_decision_and_old_item_buttons_stay_bound(self):
        from django.core.exceptions import PermissionDenied
        from .models import Audit,OrderDelivery,PriceReviewBatch,ProductSaleOverride
        from .telegram_reviews import telegram_action,telegram_digest
        ProductSaleOverride.objects.create(product=self.product,units=1,amount=1501)
        other=Product.objects.create(name='ZZ next',category=self.category,price=700)
        SourceProduct.objects.create(source='premstore',external_id='12',product_id=other.pk,last_price=700)
        self.rows.append(dict(self.rows[0],external_id='12',price=800))
        batch=PriceReviewBatch.objects.get(pk=self.fetch()['review_batch'])
        args=(71,71,'private',31);click=lambda data:telegram_action(*args,data)
        msg=telegram_digest(batch.pk);shown=batch.items.get(product_id=self.product.pk)
        controls={b['callback_data'].split(':')[3]:b['callback_data'] for row in msg['reply_markup']['inline_keyboard']
                  for b in row if 'callback_data' in b}
        self.assertFalse({'approveh','rejecth','recheckh','ask','all'} & controls.keys())
        with self.assertRaises(PermissionDenied):click(controls['pending'])  # not delivered
        OrderDelivery.objects.filter(operation__reference=str(batch.pk),recipient=71).update(state='sent',message_id=31)
        index=click(controls['pending'])
        choice=next(b['callback_data'] for row in index['reply_markup']['inline_keyboard'] for b in row if b['text']==self.product.name)
        detail=click(choice);self.assertIn('۱٬۵۰۱',detail['text'])
        self.assertFalse(batch.items.exclude(decision='').exists())
        reject=next(b['callback_data'] for row in detail['reply_markup']['inline_keyboard'] for b in row
                    if ':rejectp:' in b.get('callback_data',''))
        self.assertEqual(int(reject.rsplit(':',1)[1]),shown.pk)
        for wrong in ((81,81,'private',31),(71,71,'private',32),(71,-100,'supergroup',31)):
            with self.assertRaises(PermissionDenied):telegram_action(*wrong,reject)
        with self.assertRaises(PermissionDenied):click(f'pr:{batch.pk}:1:rejecth:0')
        reply=click(reject)
        self.assertIn('پیشنهاد رد شد',reply['text'])
        self.assertIn('قبلاً بررسی',click(reject)['text'])
        self.assertIn('قبلاً بررسی',click(f'pr:{batch.pk}:1:approveh:{shown.pk}')['text'])
        shown.refresh_from_db();self.link.refresh_from_db();self.product.refresh_from_db()
        self.assertEqual((shown.decision,shown.final_sale,self.link.review_status,self.link.proposed_price,
                          self.product.price,self.product.fixed_sale),('rejected',None,'rejected',None,1000,1501))
        log=Audit.objects.get(action='source.price.reject');self.assertEqual(log.details['telegram_admin_id'],71)
        next_item=batch.items.get(product_id=other.pk);self.assertEqual(next_item.decision,'')
        next_cb=next(b['callback_data'] for r in reply['reply_markup']['inline_keyboard'] for b in r if 'پیشنهاد بعدی' in b['text'])
        self.assertIn(other.name,click(next_cb)['text'])
        self.assertIn('تأیید شد',click(f'pr:{batch.pk}:1:approveh:{next_item.pk}')['text'])
        other.refresh_from_db();self.assertEqual(other.price,800)
        self.fetch();self.link.refresh_from_db();self.assertEqual(self.link.review_status,'rejected')

    @override_settings(BOT_CONFIG={'telegram':{'admin_ids':[71]}})
    def test_telegram_supplier_recheck_has_its_own_delivery_and_cannot_be_applied_from_a_stale_message(self):
        from django.core.exceptions import PermissionDenied
        from .models import Audit,OrderDelivery,PriceReviewBatch
        from .telegram_reviews import telegram_action,telegram_digest
        batch=PriceReviewBatch.objects.get(pk=self.fetch()['review_batch']);old=batch.items.get()
        other=SourceProduct.objects.create(source='premstore',external_id='12',product_id=3000,last_price=800,available=True)
        out=OrderDelivery.objects.get(operation__reference=str(batch.pk),recipient=71)
        out.state='sent';out.message_id=12;out.save()
        call=lambda mid,data:telegram_action(71,71,'private',mid,data)
        cb=f'pr:{batch.pk}:1:recheckh:{old.pk}';self.rows[0]['price']=1200
        with patch('portal.price_sync.fetch_catalogue',side_effect=SupplierError('supplier unavailable')):
            self.assertIn('موفق نبود',call(12,cb)['text'])
        self.link.refresh_from_db();self.assertEqual(self.link.observed_at,old.observed_at)
        with patch('portal.price_sync.fetch_catalogue',return_value=self.rows) as fetch:
            self.assertIn('بررسی مجدد انجام شد',call(12,cb)['text'])
            self.assertIn('تازه‌تری',call(12,cb)['text'])
            fetch.assert_called_once()
        fresh=PriceReviewBatch.objects.get(kind='recheck',ready=True);item=fresh.items.get()
        self.assertEqual((item.link_id,item.previous,item.observed),(self.link.pk,1100,1200))
        self.assertIn('بررسی مجدد',telegram_digest(fresh.pk)['text'])
        self.assertEqual(Audit.objects.get(action='source.price.recheck').details['review_item'],old.pk)
        delivery=OrderDelivery.objects.get(operation__topic='price_review',operation__reference=str(fresh.pk),recipient=71)
        self.assertEqual(delivery.state,'pending')
        self.assertIn('دیگر معتبر نیست',call(12,f'pr:{batch.pk}:1:rejecth:{old.pk}')['text'])
        with self.assertRaises(PermissionDenied):call(12,f'pr:{fresh.pk}:1:approvea:{item.pk}')
        self.product.refresh_from_db();self.link.refresh_from_db();other.refresh_from_db()
        self.assertEqual((self.product.price,self.link.proposed_price,self.link.review_status,other.observed_at),(1000,1200,'pending',None))
        self.assertFalse(Audit.objects.filter(action__in=['source.price.reject','source.price.apply']).exists())
        delivery.state='sent';delivery.message_id=13;delivery.save()
        self.assertIn('تأیید شد',call(13,f'pr:{fresh.pk}:1:approvea:{item.pk}')['text'])
        self.product.refresh_from_db();self.assertEqual(self.product.price,1200)

    def _tools_staff(self,*perms):
        editor=User.objects.create_user(username='price-tools',is_staff=True)
        editor.user_permissions.add(*Permission.objects.filter(content_type__app_label='portal',codename__in=perms))
        self.client.force_login(editor)
        return editor

    @override_settings(BOT_CONFIG={'telegram':{'admin_ids':[71]}})
    def test_archive_preview_then_delete_covers_applied_rejected_and_undecided_without_price_decisions(self):
        from .models import Audit,PriceReviewBatch,OrderDelivery,SupplierCatalogSnapshot,ProductInventory
        from django.test import Client
        from .telegram_reviews import telegram_action
        from .review_queue import live_pending
        editor=self._tools_staff('change_product','change_sourceproduct')
        archive='/admin/prices/reviews/archive/';clear=archive+'cleanup/'
        self.assertNotContains(self.client.get(archive),'پاک‌سازی گزارش‌های قبلی')
        self.assertEqual(self.client.post(clear,{'decision':'clear_archive','stamp':'anything'}).status_code,404)
        perm=Permission.objects.get(content_type__app_label='portal',codename='purge_price_reports')
        editor.user_permissions.add(perm)
        secure=Client(enforce_csrf_checks=True);secure.force_login(editor)
        self.assertEqual(secure.post(clear,{'decision':'clear_archive','stamp':'anything'}).status_code,403)
        def scan(price):
            self.rows[0]['price']=price
            return PriceReviewBatch.objects.get(pk=self.fetch()['review_batch'])
        def decide(b,action):
            self.client.post(f'/admin/prices/reviews/{b.pk}/',{'decision':action,'item':b.items.get().pk})
        a=scan(1100);decide(a,'approve'); r=scan(1150);decide(r,'reject')
        pending=scan(1200)
        quiet=PriceReviewBatch.objects.create(kind='refresh',ready=True)
        opened=PriceReviewBatch.objects.create(kind='manual',ready=False)
        scan(1300)
        OrderDelivery.objects.update(state='sent',message_id=32)
        self.assertContains(self.client.get(archive),'پاک‌سازی گزارش‌های قبلی')
        view=self.client.get(clear);plan=view.context['plan']
        self.assertEqual({b.pk for b in plan['rows']},{a.pk,r.pk,pending.pk,quiet.pk})
        self.assertEqual((plan['applied'],plan['rejected'],plan['undecided'],plan['quiet']),(1,1,1,1))
        signed={'decision':'clear_archive','stamp':view.context['stamp']}
        newer=scan(1400)
        self.assertEqual(self.client.post(clear,signed).status_code,409)
        self.assertTrue(PriceReviewBatch.objects.filter(pk=a.pk).exists())
        self.link.refresh_from_db();before=SourceProduct.objects.values().get(pk=self.link.pk)
        snap=SupplierCatalogSnapshot.objects.get().entries
        inventory=ProductInventory.objects.create(product=self.product,remaining=9)
        logs=Audit.objects.count();notices=OrderDelivery.objects.count()
        signed['stamp']=self.client.get(clear).context['stamp']
        result=self.client.post(clear,signed);self.assertEqual(result.status_code,302)
        self.assertEqual(set(PriceReviewBatch.objects.values_list('pk',flat=True)),{opened.pk,newer.pk})
        self.assertEqual(Audit.objects.count(),logs+1);self.assertEqual(Audit.objects.get(action='source.review.cleanup').actor_id,editor.pk)
        self.assertEqual(OrderDelivery.objects.count(),notices)
        self.assertEqual(SourceProduct.objects.values().get(pk=self.link.pk),before)
        self.assertEqual(SupplierCatalogSnapshot.objects.get().entries,snap);inventory.refresh_from_db()
        self.assertEqual((Product.objects.get().price,inventory.remaining),(1100,9))
        self.assertEqual(live_pending().get().batch_id,newer.pk)
        self.assertEqual(self.client.post(clear,signed).status_code,409)
        self.assertIn('دیگر در بایگانی نیست',telegram_action(71,71,'private',32,f'pr:{a.pk}:1:all:0')['text'])

    @override_settings(BOT_CONFIG={'telegram':{'admin_ids':[71]}})
    def test_purge_protects_live_decision_recheck_binding_current_and_both_outboxes(self):
        from .models import PriceReviewBatch,OrderDelivery,ChatEmailDelivery,OperationNotice
        from .telegram_reviews import telegram_action
        from .report_archive import prune_expired
        self._tools_staff('view_product','view_sourceproduct','purge_price_reports')
        url='/admin/prices/reviews/archive/cleanup/'
        b=PriceReviewBatch.objects.get(pk=self.fetch()['review_batch'])
        i=b.items.get()
        OrderDelivery.objects.filter(operation__reference=str(b.pk)).update(state='sent',message_id=22)
        with patch('portal.price_sync.fetch_catalogue',return_value=self.rows):
            telegram_action(71,71,'private',22,f'pr:{b.pk}:1:recheckh:{i.pk}')
        reply=PriceReviewBatch.objects.get(kind='recheck')
        def batch():return PriceReviewBatch.objects.create(kind='manual',ready=True)
        mail,tg,old,current=[batch() for _ in range(4)]
        for h,model,state in [(mail,ChatEmailDelivery,'sending'),(tg,OrderDelivery,'stopped')]:
            op=OperationNotice.objects.create(topic='price_review',origin='system',reference=str(h.pk),prepared=True)
            model.objects.create(operation=op,recipient=71,due_at=timezone.now(),state=state,
                                 **({'topic':'price_review','destination_key':'a'*64} if model is ChatEmailDelivery else {}))
        far=timezone.now()-timedelta(days=31)
        PriceReviewBatch.objects.update(created_at=far)
        preview=self.client.get(url);self.assertEqual([x.pk for x in preview.context['plan']['rows']],[old.pk])
        self.client.post(url,{'decision':'clear_archive','stamp':preview.context['stamp']})
        self.assertEqual(prune_expired(),0)
        self.assertIn('تأیید شد',telegram_action(71,71,'private',22,f'pr:{reply.pk}:1:approvea:{reply.items.get().pk}')['text'])
        self.assertEqual(prune_expired(),1)  # bound child has aged out, its root still existed until removal
        self.assertTrue(PriceReviewBatch.objects.filter(pk=b.pk).exists())
        self.assertEqual(prune_expired(),1)
        self.assertEqual(set(PriceReviewBatch.objects.values_list('pk',flat=True)),{mail.pk,tg.pk,current.pk})

    def test_archive_cannot_retire_the_only_current_proposal_of_an_older_source(self):
        from .models import PriceReviewBatch
        from .report_archive import archive_plan
        from .review_queue import live_pending
        b=self.fetch()['review_batch']
        PriceReviewBatch.objects.create(kind='manual',ready=True)
        self.assertTrue(live_pending().filter(batch_id=b).exists())
        self.assertEqual(archive_plan()['rows'],[])

    def test_targeted_check_records_evidence_but_never_applies_a_price_or_resets_schedule(self):
        self.config.enabled=True;self.config.require_approval=False
        self.config.last_success=self.config.last_attempt=timezone.now()-timedelta(minutes=15)
        self.config.save()
        self.link.source_url='https://premstore.ir/product/example/'
        self.link.sync_enabled=False;self.link.save()
        missing=SourceProduct.objects.create(source='premstore',external_id='12',product_id=2002,last_price=800,available=True)
        untouched=SourceProduct.objects.create(source='premstore',external_id='13',product_id=2003,last_price=200,available=True)
        url=self.link.source_url+'?attribute_pa_plan=pro'
        self.rows[0].update(available=False,item_url=url)
        with patch('portal.price_sync.fetch_catalogue',return_value=self.rows) as fetcher:
            result=sync_source('premstore',link_ids=[self.link.pk,missing.pk])
        fetcher.assert_called_once()
        self.assertEqual((result['checked'],result['unavailable'],result['missing']),(2,1,1))
        self.link.refresh_from_db();missing.refresh_from_db();untouched.refresh_from_db()
        self.assertEqual((self.link.review_status,self.link.last_price,self.link.evidence_url,self.link.proposed_price),
                         ('unavailable',1100,url,None))
        self.assertEqual(self.link.source_url,'https://premstore.ir/product/example/')
        self.assertEqual((missing.review_status,missing.available,missing.last_price),('missing',False,800))
        self.assertIsNone(untouched.observed_at)
        self.assertFalse(self.link.sync_enabled)
        self.rows[0]['available']=True
        SourceProduct.objects.filter(pk=self.link.pk).update(sync_enabled=True)
        with patch('portal.price_sync.fetch_catalogue',return_value=self.rows):
            result=sync_source('premstore',link_ids=[self.link.pk])
        self.assertEqual((result['pending'],result['applied']),(1,0))
        self.product.refresh_from_db();self.assertEqual(self.product.price,1000)
        config=SourceSyncSettings.objects.get(pk=self.config.pk)
        self.assertEqual((config.running_until,config.last_attempt,config.last_success),
                         (None,self.config.last_attempt,self.config.last_success))
        self.link.refresh_from_db()
        with patch('portal.price_sync.fetch_catalogue',side_effect=SupplierError('ارتباط ناموفق')):
            with self.assertRaises(SupplierError):sync_source('premstore',link_ids=[self.link.pk])
        self.assertEqual(SourceProduct.objects.get(pk=self.link.pk).observed_at,self.link.observed_at)

    def test_recheck_one_group_and_filtered_all_fetch_each_source_once(self):
        self._tools_staff('change_sourceproduct','change_product')
        dena=Product.objects.create(name='Second plan',category=self.category,price=1200)
        other=SourceProduct.objects.create(source='denapanel',external_id='11',product_id=dena.pk,last_price=1200)
        third=SourceProduct.objects.create(source='premstore',external_id='12',product_id=3000,last_price=900,available=True)
        def get_rows(source,**_):
            return self.rows if source=='premstore' else [{'external_id':'11','price':1300,'price_per':1,'available':True}]
        url='/admin/portal/sourceproduct/'
        with patch('portal.price_sync.fetch_catalogue',side_effect=get_rows) as fetcher:
            self.assertEqual(self.client.post(url,{'_dp_recheck':other.pk}).status_code,302)
            self.assertEqual(fetcher.call_count,1)
            self.assertIsNone(SourceProduct.objects.get(pk=self.link.pk).observed_at)
            fetcher.reset_mock()
            self.client.post(url,{'action':'recheck_selected','_selected_action':[other.pk,self.link.pk]})
            self.assertEqual({c.args[0] for c in fetcher.call_args_list},{'denapanel','premstore'})
            self.assertEqual(fetcher.call_count,2)
            fetcher.reset_mock()
            self.client.post(url+'?q=Test%20plan',{'_dp_recheck':'results'})
            self.assertEqual(fetcher.call_count,1)
            self.assertEqual(fetcher.call_args.args[0],'premstore')
        self.assertIsNone(SourceProduct.objects.get(pk=third.pk).observed_at)

    def test_profit_edits_are_scoped_validated_and_used_once_in_quotes(self):
        from decimal import Decimal
        from .pricing import pricing_for
        from .models import Audit,ProductTax
        self._tools_staff('change_product','change_sourceproduct')
        ProductTax.objects.create(product=self.product,percent=10)
        other=Product.objects.create(name='No source',category=self.category,price=1000)
        keep=Product.objects.create(name='Keep',category=self.category,price=1000,product_profit_percent=3)
        base='/admin/portal/product/'
        self.fetch()
        opened=self.client.post(base,{'action':'set_profit','_selected_action':[self.product.pk,other.pk]})
        self.assertEqual(opened.context['count'],2)
        token={'_dp_profit_selection':opened.context['selection']}
        for invalid in ('','-1','NaN','0.00001','1000000'):
            res=self.client.post(base,{**token,'percent':invalid})
            self.assertIn('percent',res.context['form'].errors)
        self.assertEqual(self.client.post(base,{**token,'percent':'۱۲٫۵'}).status_code,302)
        self.product.refresh_from_db();other.refresh_from_db();keep.refresh_from_db()
        self.assertEqual((self.product.price,self.product.product_profit_percent,other.product_profit_percent,keep.product_profit_percent),
                         (1000,Decimal('12.5'),Decimal('12.5'),3))
        self.assertEqual(pricing_for(self.product).quote(1).total,1238)
        self.assertEqual(Audit.objects.filter(action='product.profit').count(),2)
        self.assertFalse(apply_proposal(self.link.pk))  # fetched with the previous markup
        self.client.post(base,{**token,'percent':99})
        self.product.refresh_from_db();self.assertEqual(self.product.product_profit_percent,Decimal('12.5'))
        url='/admin/portal/sourceproduct/'
        opened=self.client.post(url,{'_dp_profit':self.link.pk})
        self.assertEqual(opened.context['count'],1)
        self.client.post(url,{'_dp_profit_selection':opened.context['selection'],'percent':'۰'})
        self.product.refresh_from_db();other.refresh_from_db();self.link.refresh_from_db()
        self.assertEqual((self.product.product_profit_percent,other.product_profit_percent,self.link.last_price),(0,Decimal('12.5'),1100))

    def test_one_source_action_needs_both_permissions_and_csrf(self):
        from django.test import Client
        url='/admin/portal/sourceproduct/'
        user=self._tools_staff('change_sourceproduct')
        with patch('portal.price_sync.fetch_catalogue') as fetch:
            self.assertEqual(self.client.post(url,{'_dp_recheck':self.link.pk}).status_code,404)
            self.assertEqual(self.client.post(url,{'_dp_profit':self.link.pk}).status_code,404)
            user.user_permissions.add(Permission.objects.get(content_type__app_label='portal',codename='change_product'))
            secure=Client(enforce_csrf_checks=True);secure.force_login(user)
            self.assertEqual(secure.post(url,{'_dp_recheck':'results'}).status_code,403)
            self.assertEqual(secure.post(url,{'_dp_profit':self.link.pk}).status_code,403)
            self.assertEqual(secure.post(url,{'_dp_approve':1}).status_code,403)
            fetch.assert_not_called()

    def add_family_plan(self):
        from .models import ProductVisual
        self.link.source_url='https://premstore.ir/product/example/'
        self.link.family_name='Example family'
        self.link.family_summary='Family introduction'
        self.link.save()
        ProductVisual.objects.create(product_id=self.product.pk,plan_name='Monthly')
        plan=Product.objects.create(name='Example - Annual',category=self.category,price=2400,
            min_order=1,max_order=1,platform='ai',show_on_website=True)
        ProductVisual.objects.create(product_id=plan.pk,plan_name='Annual')
        SourceProduct.objects.create(source='premstore',external_id='12',product_id=plan.pk,
            source_url=self.link.source_url,family_name='Example family',last_price=2400,available=True)
        return plan

    def test_catalog_groups_parent_but_retains_plan_identity(self):
        from .store_catalog import families
        from .models import ProductPageCopy,ProductTax
        plan=self.add_family_plan()
        ProductTax.objects.create(product=plan,percent=10)
        ProductPageCopy.objects.create(product=plan,intro='یک سال برای {min} حساب <نمونه> · پریم استور')
        groups=families()
        self.assertEqual(len(groups),1)
        self.assertEqual(groups[0].name,'Example family')
        self.assertEqual(groups[0].minimum,1000)
        self.assertEqual({p.pk for p in groups[0].plans},{self.product.pk,plan.pk})
        response=self.client.get('/services/')
        self.assertEqual(response.status_code,200)
        self.assertContains(response,'data-family-card',count=1)
        url=groups[0].plans_url
        self.assertContains(response,f'href="{url}"')
        self.assertNotContains(response,'Annual');self.assertNotContains(response,'<details class="family-card"')
        response=self.client.get(url)
        self.assertContains(response,'<h1>خرید اشتراک Example family</h1>')
        self.assertContains(response,'CollectionPage');self.assertNotContains(response,'schema.org/InStock')
        self.assertContains(response,'یک سال برای ۱ حساب &lt;نمونه&gt;');self.assertNotContains(response,'پریم استور')
        self.assertNotContains(response,self.link.source_url)
        for sku in (self.product,plan):
            self.assertContains(response,f'href="{sku.get_absolute_url()}"')
            self.assertContains(response,f'href="{url}?plan={sku.pk}#purchase"')
        self.assertNotContains(response,'name="target"')
        self.assertContains(self.client.get('/sitemap.xml'),f'<loc>https://dawnpanel.ir{url}</loc>',count=1)
        # Changing the default selection by price never changes the family URL.
        self.product.price=2800;self.product.save(update_fields=['price'])
        self.assertEqual(self.client.get(url).context['selected'].pk,plan.pk)
        self.assertContains(self.client.get('/services/'),f'href="{url}"')
        response=self.client.get(url,{'plan':plan.pk})
        self.assertContains(response,'aria-current="true"')
        self.assertContains(response,'noindex,follow')
        self.assertContains(response,f'<link rel="canonical" href="https://dawnpanel.ir{url}">')
        self.assertContains(response,f'<form method="post" action="{plan.get_absolute_url()}">')
        self.assertEqual(response.context['quote'].total,2640)
        self.assertNotIn('order_draft',self.client.session)
        self.assertNotIn('checkout',self.client.session)
        self.assertEqual(self.client.post(url,{'quantity':1}).status_code,405)
        self.assertEqual(self.client.get(plan.get_absolute_url()).context['product'].pk,plan.pk)

    def test_comparison_only_uses_public_siblings_and_keeps_unavailable_variants(self):
        chosen=self.add_family_plan()
        url=f'/services/plans/{min(self.product.pk,chosen.pk)}/'
        other=Product.objects.create(name='Other family',category=self.category,platform='ai',price=500,show_on_website=True)
        hidden=Product.objects.create(name='نام پنهان',category=self.category,platform='ai',price=700,show_on_telegram=True)
        SourceProduct.objects.create(source='premstore',external_id='13',product_id=hidden.pk,
                                    source_url=self.link.source_url,last_price=700,available=True)
        for query in (f'plan={other.pk}',f'plan={hidden.pk}',f'plan={chosen.pk}&plan={self.product.pk}','plan=','plan=x'):
            self.assertEqual(self.client.get(url+'?'+query).status_code,404)
        self.assertEqual(self.client.get(f'/services/plans/{hidden.pk}/').status_code,404)
        SourceProduct.objects.filter(product_id=chosen.pk).update(available=False)
        response=self.client.get(url,{'plan':chosen.pk})
        self.assertContains(response,'Annual');self.assertContains(response,'ناموجود')
        self.assertNotContains(response,'name="quantity"');self.assertNotContains(response,hidden.name)
        self.assertEqual(response.context['orderable_count'],1)
        self.link.available=False;self.link.save(update_fields=['available'])
        response=self.client.get(url)
        self.assertEqual(response.context['orderable_count'],0);self.assertNotContains(response,'name="quantity"')
        chosen.show_on_website=False;chosen.save()
        self.assertRedirects(self.client.get(url),self.product.get_absolute_url())

    def test_tier_navigation_and_comparison_cover_every_real_variant(self):
        from .models import ProductVisual
        plan=self.add_family_plan()
        ProductVisual.objects.filter(product_id=plan.pk).update(plan_name='پلاس یک‌ماهه')
        for i,name in enumerate(('پلاس سه‌ماهه','Go یک‌ماهه','کدکس ۲۵۰۰ کردیت'),20):
            extra=Product.objects.create(name=name,category=self.category,platform='ai',price=i*100,show_on_website=True)
            SourceProduct.objects.create(source='premstore',external_id=str(i),product_id=extra.pk,
                                         source_url=self.link.source_url,last_price=200,available=True)
        response=self.client.get(f'/services/plans/{self.product.pk}/',{'plan':plan.pk})
        groups={g['key']:g for g in response.context['groups']}
        self.assertEqual({k:len(g['rows']) for k,g in groups.items()},{'go':1,'plus':2,'codex':1,'other':1})
        self.assertContains(response,'class="picker-option',count=5)
        self.assertTrue(groups['plus']['active']);self.assertEqual(groups['plus']['entry'].pk,plan.pk)

    def test_purchase_search_titles_and_visible_delivery_copy(self):
        from .models import ProductPageCopy
        chosen=self.add_family_plan()
        intro='فعال‌سازی روی حساب خودتان؛ شرایط همین پلن را بررسی کنید.'
        ProductPageCopy.objects.create(product_id=chosen.pk,intro=intro)
        url=f'/services/plans/{min(self.product.pk,chosen.pk)}/'
        response=self.client.get(url)
        self.assertContains(response,'<title>خرید اشتراک ')
        self.assertContains(response,'<h1>خرید اشتراک ')
        self.assertContains(response,'class="option-description"')
        self.assertContains(response,intro)
        self.assertContains(response,'قیمت نهایی سفارش کجا مشخص می‌شود؟')
        self.assertContains(response,'<link rel="canonical" href="https://dawnpanel.ir'+url+'">')
        self.assertContains(self.client.get(url,{'plan':chosen.pk}),'noindex,follow')
        detail=self.client.get(chosen.get_absolute_url())
        self.assertContains(detail,'<title>خرید ')
        ProductPageCopy.objects.filter(product_id=chosen.pk).update(heading='عنوان اختصاصی فروشنده')
        self.assertContains(self.client.get(chosen.get_absolute_url()),'<title>عنوان اختصاصی فروشنده | دان‌پنل</title>')

    def test_family_search_matches_plan_not_just_parent(self):
        self.add_family_plan()
        response=self.client.get('/services/',{'q':'Annual'})
        self.assertEqual(response.context['page'].paginator.count,1)
        self.assertEqual(len(response.context['page'][0].plans),2)

    def test_catalog_normalizes_persian_letters_joiners_and_digits(self):
        self.product.name='تلگرام پریمیوم ۱۲ ماهه'
        self.product.save()
        result=self.client.get('/services/',{'q':'  پريميوم\u200c١٢ تلگرام  '})
        self.assertEqual(result.context['page'].paginator.count,1)

    def test_reaction_search_requires_the_requested_symbol_as_well_as_the_words(self):
        for name in ('ری‌اکشن ❤️','ری‌اکشن ❤‍🔥','ری‌اکشن 🇮🇷','پکیج ❤️ و 👍'):
            Product.objects.create(name=name,category=self.category,price=700,platform='rubika',show_on_website=True)
        for query,names in [('❤',{'ری‌اکشن ❤️','پکیج ❤️ و 👍'}),('ری اكشن ❤️',{'ری‌اکشن ❤️'}),
                            ('❤️‍🔥',{'ری‌اکشن ❤‍🔥'}),('🇮🇷',{'ری‌اکشن 🇮🇷'}),('💎',set())]:
            with self.subTest(query=query):
                response=self.client.get('/services/',{'q':query})
                self.assertEqual({f.name for f in response.context['page']},names)

    def test_subcategory_options_keep_siblings_when_search_is_empty(self):
        extra=Category.objects.create(name='Sibling')
        Product.objects.create(name='Sibling item',category=extra,platform='ai',price=500,show_on_website=True)
        result=self.client.get('/services/',{'section':'ai','category':self.category.pk,'q':'no matching product'})
        self.assertEqual(result.context['page'].paginator.count,0)
        self.assertEqual({cat.pk for cat in result.context['catalog_categories']},{extra.pk,self.category.pk})

    def test_messaging_collection_does_not_include_subscriptions(self):
        messages=Category.objects.create(name='Channels')
        for index in range(13):
            Product.objects.create(name='Channel service '+str(index),category=messages,
                                   platform='rubika',price=500,show_on_website=True)
        response=self.client.get('/services/',{'collection':'messaging','sort':'price'})
        self.assertEqual(response.context['page'].paginator.count,13)
        self.assertContains(response,'collection=messaging&amp;sort=price&amp;page=2')
        self.assertNotContains(response,self.product.name)
        self.assertEqual(self.client.get('/services/?collection=subscriptions').context['page'].paginator.count,1)

    def test_service_type_finds_both_imports_and_protects_old_filter_links(self):
        from .models import PublishedWebPlan
        old=Category.objects.create(name='خدمات بله')
        new=Category.objects.create(name='🔥 خدمات اپلیکیشن بله')
        def service(name,cat,platform='bale',**kwargs):
            return Product.objects.create(name=name,category=cat,platform=platform,price=100,
                show_on_website=True,**kwargs)
        views=[service('بازدید ۵ پست آخر کانال بله',old),service('ویو (بازدید) 5 پست آخر کانال بله',new)]
        react=service('بسته ری‌اکشن مثبت',new)
        react.is_active=False;react.save(update_fields=['is_active'])
        self.assertTrue(PublishedWebPlan.objects.filter(product_id=react.pk).exists())
        service('واکنش نامنتشر',new,is_active=False);service('واکنش فقط ربات',new,'telegram')
        rubika=service('ری اكشن قلب ❤',old,'rubika')
        path='/services/category/bale/'
        landing=self.client.get(path)
        self.assertEqual({x['key']:x['count'] for x in landing.context['kind_options']},{'post-views':2,'reactions':1})
        self.assertNotContains(landing,'🔥 خدمات اپلیکیشن بله');self.assertNotContains(landing,'id="store-subcategory"')
        plan_ids=lambda response:{f.first.pk for f in response.context['page']}
        self.assertEqual(plan_ids(self.client.get(path,{'category':'post-views'})),{p.pk for p in views})
        held=self.client.get(path,{'category':'reactions'})
        self.assertEqual(plan_ids(held),{react.pk});self.assertContains(held,'ناموجود');self.assertContains(held,'noindex,follow')
        self.assertNotContains(held,'#purchase"');self.assertContains(held,f'href="{react.get_absolute_url()}"')
        self.assertContains(held,f'<link rel="canonical" href="https://dawnpanel.ir{path}">')
        self.assertContains(self.client.get(react.get_absolute_url()),path+'?category=reactions#service-types')
        self.assertEqual(plan_ids(self.client.get(path,{'category':new.pk})),{views[1].pk,react.pk})
        self.assertEqual(plan_ids(self.client.get('/services/',{'category':old.pk})),{views[0].pk,rubika.pk})
        for params in ({'category':'reactions'},{'collection':'messaging','category':'reactions'}):
            self.assertEqual(plan_ids(self.client.get('/services/',params)),{react.pk,rubika.pk})
        self.assertNotContains(self.client.get('/services/?collection=subscriptions'),'value="reactions"')
        self.assertNotContains(self.client.get('/sitemap.xml'),'?category=')

    def test_service_type_links_persist_search_and_sort_but_start_on_page_one(self):
        from html.parser import HTMLParser
        from urllib.parse import parse_qs,urlsplit
        class Choices(HTMLParser):
            def __init__(self):super().__init__();self.links=[];self.in_types=False
            def handle_starttag(self,k,attrs):
                a=dict(attrs)
                if k=='nav' and a.get('id')=='service-types':self.in_types=True
                if k=='a' and self.in_types:self.links.append((a['href'],a.get('aria-current')))
            def handle_endtag(self,k):
                if k=='nav':self.in_types=False
        def add(name,i):
            return Product.objects.create(name=name,category=self.category,platform='rubika',price=100+i,show_on_website=True)
        reactions=[add('ری‌اکشن پست روبیکا '+str(i),i) for i in range(13)]
        add('ممبر کانال روبیکا',13);add('👁 بازدید پست روبیکا',14)
        path='/services/category/rubika/'
        response=self.client.get(path,{'q':'پست','sort':'price','page':'2','category':'reactions'})
        self.assertEqual([f.first.pk for f in response.context['page']],[reactions[-1].pk])
        links=Choices();links.feed(response.content.decode())
        options={}
        for url,active in links.links:
            parts=urlsplit(url);qs=parse_qs(parts.query)
            self.assertEqual(parts.path,path);self.assertEqual(qs['q'],['پست']);self.assertEqual(qs['sort'],['price'])
            self.assertNotIn('page',qs);k=qs.get('category',[''])[0];options[k]=url
            self.assertEqual(bool(active),k=='reactions')
        self.assertEqual(set(options),{'','channel-members','reactions','post-views'})
        empty=self.client.get(options['channel-members'])
        self.assertEqual(empty.context['page'].paginator.count,0)
        self.assertEqual({v['key']:v['count'] for v in empty.context['kind_options']},
            {'channel-members':0,'reactions':13,'post-views':1})
        self.assertEqual(self.client.get(options['post-views']).context['page'].paginator.count,1)

    def test_card_minimum_uses_actual_quantity_total_not_pack(self):
        from .store_catalog import families
        Product.objects.filter(pk=self.product.pk).update(price_per=1000,min_order=100)
        self.assertEqual(families()[0].minimum,100)

    def test_subscription_social_is_not_telegram_services(self):
        from .store_catalog import families
        self.category.name='شبکه‌های اجتماعی'
        self.category.save()
        Product.objects.filter(pk=self.product.pk).update(platform='other')
        self.assertEqual(families()[0].section,'social')
        self.assertRedirects(self.client.get('/services/?section=telegram'),'/services/?collection=messaging')
        self.assertEqual(self.client.get('/services/category/social/').context['page'].paginator.count,1)

    def test_unavailable_plan_keeps_its_url_offer_and_cover_until_restock(self):
        plan=self.add_family_plan()
        url=plan.get_absolute_url()
        self.product.price=4900;self.product.save()
        self.rows.append(dict(self.rows[0],external_id='12',price=2400,available=False))
        self.fetch()
        for missing in (False,True):
            if missing:
                self.rows.pop();self.fetch()
            f=self.client.get('/services/').context['page'][0]
            self.assertEqual(([p.pk for p in f.plans],f.minimum),([self.product.pk,plan.pk],4900))
            detail=self.client.get(url)
            self.assertContains(detail,'ناموجود');self.assertContains(detail,'https://schema.org/OutOfStock')
            self.assertContains(detail,'index,follow,max-image-preview:large');self.assertContains(detail,'https://dawnpanel.ir'+url)
            self.assertNotContains(detail,'name="quantity"');self.assertContains(self.client.get('/sitemap.xml'),url)
            self.assertEqual(self.client.head(url).status_code,200)
            self.assertEqual(self.client.get(f'/product-cover/{plan.pk}.jpg').status_code,200)
            self.assertTemplateUsed(self.client.post(url,{'quantity':1,'target':'test'}),'product.html')
            self.assertNotIn('order_draft',self.client.session)
        self.rows.append(dict(self.rows[0],external_id='12',price=2400));self.fetch()
        page=self.client.get(url);self.assertContains(page,'https://schema.org/InStock')
        self.assertContains(page,'name="quantity"');self.assertEqual(page.context['family'].minimum,2400)

    def test_legacy_brand_plans_share_card_without_supplier_mapping(self):
        from .store_catalog import families
        self.link.family_name='ChatGPT'
        self.link.source_url='https://premstore.ir/product/chatgpt/'
        self.link.save()
        legacy=Product.objects.create(name='ChatGPT original merchant plan',category=self.category,
            price=900,platform='ai',show_on_website=True)
        groups=families()
        self.assertEqual(len(groups),1)
        self.assertEqual(len(groups[0].plans),2)
        self.assertFalse(SourceProduct.objects.filter(product_id=legacy.pk).exists())
        self.assertEqual(self.client.get(legacy.get_absolute_url()).status_code,200)

    def reviewed_pair(self):
        from .service_art import SERVICE_TITLES
        self.link.external_id='277';self.link.family_name='ChatGPT';self.link.source_url='https://premstore.ir/product/chatgpt/';self.link.save()
        self.product.name='ChatGPT - Go';self.product.max_order=1;self.product.save()
        return Product.objects.create(pk=32,name=SERVICE_TITLES['ai'][32],category=Category.objects.create(name='Native'),
            platform='ai',price=850,min_order=1,max_order=1,show_on_website=True,show_on_telegram=True)

    def test_reviewed_mirror_keeps_old_links_filters_drafts_and_selects_preferred_sku(self):
        from .models import ProductTax
        from .store_catalog import families
        legacy=self.reviewed_pair()
        ProductTax.objects.create(product_id=self.product.pk,percent=10)
        f,=families();self.assertEqual([p.pk for p in f.plans],[self.product.pk])
        self.assertEqual(f.minimum,1100)
        self.assertRedirects(self.client.get(legacy.get_absolute_url()),self.product.get_absolute_url(),status_code=302)
        self.assertEqual(self.client.get('/services/',{'q':'کد فعال‌سازی','category':legacy.category_id}).context['page'].paginator.count,1)
        self.assertNotContains(self.client.get('/sitemap.xml'),legacy.get_absolute_url())
        self.assertTrue(Product.objects.get(pk=legacy.pk).show_on_telegram)
        user=User.objects.create_user(username='alias-buyer')
        self.client.force_login(user)
        session=self.client.session
        session['order_draft']={'product_id':legacy.pk,'quantity':1,'at':timezone.now().timestamp()};session.save()
        self.assertTrue(self.client.get(legacy.get_absolute_url(),follow=True).context['restored'])
        self.client.post(legacy.get_absolute_url(),{'quantity':1,'target':'test'})
        pending=self.client.session['checkout']
        self.assertEqual((pending['product_id'],pending['quoted_total']),(self.product.pk,1100))
        self.assertFalse(SourceProduct.objects.filter(product_id=legacy.pk).exists())

    @override_settings(CACHES={'default':{'BACKEND':'django.core.cache.backends.dummy.DummyCache'}})
    def test_bestsellers_pool_real_purchases_without_changing_the_selected_plan(self):
        from .models import OrderEvent
        native=self.reviewed_pair()
        def product(name,price=600,**fields):
            return Product.objects.create(name=name,category=self.category,platform='ai',price=price,
                          show_on_website=fields.pop('show_on_website',True),**fields)
        annual=product('Annual',price=3000)
        SourceProduct.objects.create(source='premstore',external_id='12',product_id=annual.pk,available=True,
                last_price=annual.price,source_url=self.link.source_url,family_name=self.link.family_name)
        pack=product('Large pack',price=500);similar=product('Another option')
        hidden=product('Bot-only plan',show_on_website=False);sold=product('Unavailable plan')
        sold.is_active=False;sold.save(update_fields=['is_active'])
        user=LegacyUser.objects.create(user_id=101)
        def purchase(p,*,status='completed',quantity=1,channel=None,total=800):
            order=Order.objects.create(user=user,product_id=p.pk,product_name=p.name,quantity=quantity,total_price=total,
                unit_price=800,tracking_code='private-receipt',target_link='private-target',status=status)
            if channel:OrderEvent.objects.create(order=order,channel=channel)
        purchase(native,channel='telegram');purchase(annual,channel='web');purchase(self.product)
        purchase(pack,quantity=1000000);purchase(pack)
        for state in ('pending','confirmed','cancelled','rejected'):purchase(similar,status=state)
        purchase(similar,total=0)
        for _ in range(5):purchase(hidden);purchase(sold)
        home=self.client.get('/')
        self.assertContains(home,'پرفروش‌های دان‌پنل')
        self.assertEqual([(f.first.pk,f.completed_orders) for f in home.context['families']],[(self.product.pk,3),(pack.pk,2)])
        self.assertNotContains(home,hidden.name);self.assertNotContains(home,'private-target')
        family_url=home.context['families'][0].plans_url
        self.assertContains(home,f'href="{family_url}"');self.assertNotContains(home,native.get_absolute_url())
        ids=lambda response:[f.first.pk for f in response.context['page']]
        self.assertEqual(ids(self.client.get('/ai/')),[self.product.pk,pack.pk,similar.pk,sold.pk])
        self.assertEqual(ids(self.client.get('/ai/',{'sort':'price'})),[pack.pk,similar.pk,self.product.pk,sold.pk])
        self.assertEqual(ids(self.client.get('/ai/',{'q':'Large pack'})),[pack.pk])
        picker=self.client.get(family_url,{'plan':annual.pk})
        self.assertEqual(picker.context['selected'].pk,annual.pk)
        for page in [picker,self.client.get(annual.get_absolute_url())]:
            self.assertEqual([f.first.pk for f in page.context['related']],[pack.pk,similar.pk,sold.pk])
            self.assertContains(page,f'<form method="post" action="{annual.get_absolute_url()}">')

    def test_no_alias_can_bypass_supplier_stock_and_standalone_fallback_must_be_published(self):
        from .store_catalog import families
        legacy=self.reviewed_pair()
        self.link.available=False;self.link.save()
        self.assertFalse(public_products().filter(pk__in=[legacy.pk,self.product.pk]).exists())
        response=self.client.get(legacy.get_absolute_url(),follow=True)
        self.assertEqual(response.redirect_chain,[(self.product.get_absolute_url(),302)])
        self.assertContains(response,'https://schema.org/OutOfStock')
        self.assertNotContains(self.client.post(legacy.get_absolute_url(),{'quantity':1}),'name="quantity"')
        self.assertNotIn('order_draft',self.client.session)
        self.product.show_on_website=False;self.product.save()
        self.assertContains(self.client.get(legacy.get_absolute_url()),'https://schema.org/OutOfStock')
        self.link.available=True;self.link.save()
        self.product.show_on_website=False;self.product.save()
        self.assertEqual(families()[0].first.pk,legacy.pk)
        self.assertEqual(self.client.get(legacy.get_absolute_url()).status_code,200)

    def test_different_delivery_and_recycled_ids_do_not_hide_real_variants(self):
        from .store_catalog import families
        legacy=self.reviewed_pair()
        legacy.name='ChatGPT - آماده سفارشی';legacy.save()
        self.assertEqual({p.pk for p in families()[0].plans},{legacy.pk,self.product.pk})

    def test_rubika_duplicate_is_one_card_and_other_reactions_remain_distinct(self):
        from .store_catalog import families
        from .service_art import SERVICE_TITLES
        def service(pk,source_id,name):
            return Product.objects.create(pk=pk,category=self.category,name=name,platform='rubika',price=20000,
                min_order=100,max_order=1000,price_per=1000,show_on_website=True,
                description=f'شناسه خدمت در سایت قبلی: #{source_id}؛')
        a=service(30,6,SERVICE_TITLES['rubika'][30])
        b=service(31,8,a.name)
        other=service(777,9,'ری اکشن چشم 😁')
        groups=[f for f in families() if f.section=='rubika']
        self.assertEqual({f.first.pk for f in groups},{a.pk,other.pk})
        self.assertRedirects(self.client.get(b.get_absolute_url()),a.get_absolute_url(),status_code=302)
        a.is_active=False;a.save()
        self.assertEqual(self.client.get(b.get_absolute_url()).status_code,200)

    def test_supplier_approval_changes_base_only_after_merchant_sets_tax(self):
        from .models import ProductTax
        from .services import price_for
        self.fetch()
        ProductTax.objects.create(product_id=self.product.pk,percent='9.50')
        self.assertTrue(apply_proposal(self.link.pk))
        self.product.refresh_from_db()
        self.assertEqual(self.product.price,1100)
        self.assertEqual(price_for(self.product,1),(1205,1100))

    def test_post_selected_plan_keeps_existing_checkout_contract(self):
        plan=self.add_family_plan()
        user=User.objects.create_user(username='family-buyer')
        self.client.force_login(user)
        picker=self.client.get(f'/services/plans/{self.product.pk}/',{'plan':plan.pk})
        self.assertContains(picker,'name="target"');self.assertContains(picker,'action="'+plan.get_absolute_url()+'"')
        self.assertNotIn('checkout',self.client.session)
        response=self.client.post(plan.get_absolute_url(),{'quantity':1,'target':'buyer@example.test'})
        self.assertEqual(response.status_code,200)
        self.assertTemplateUsed(response,'review.html')
        self.assertEqual(self.client.session['checkout']['product_id'],plan.pk)
        self.assertEqual(self.client.session['checkout']['quoted_total'],2400)
        self.assertNotContains(self.client.get(f'/services/plans/{self.product.pk}/'), 'buyer@example.test')
        self.product.refresh_from_db()
        self.assertEqual(self.product.price,1000)

    def test_metadata_refresh_never_changes_prices_or_observations(self):
        from django.core.management import call_command
        self.add_family_plan()
        self.fetch()
        self.link.refresh_from_db()
        old=(self.link.last_price,self.link.proposed_price,self.link.observed_at,self.link.review_status,self.link.available)
        with patch('portal.management.commands.refresh_catalog_metadata.fetch_catalogue',return_value=[{
            'external_id':'11','url':self.link.source_url,'family_name':'New title',
            'family_summary':'New summary','price':999999,'available':False}]):
            call_command('refresh_catalog_metadata')
        self.link.refresh_from_db()
        self.assertEqual(self.link.family_name,'New title')
        self.assertEqual((self.link.last_price,self.link.proposed_price,self.link.observed_at,self.link.review_status,self.link.available),old)
        self.product.refresh_from_db()
        self.assertEqual(self.product.price,1000)

    def test_telegram_service_is_hidden_on_web_without_disabling_bot(self):
        self.product.platform='telegram'
        self.product.show_on_telegram=True
        self.product.save()
        self.assertFalse(public_products().filter(pk=self.product.pk).exists())
        self.assertEqual(self.client.get(self.product.get_absolute_url()).status_code,404)
        self.assertEqual(self.client.get(f'/product-cover/{self.product.pk}.jpg').status_code,404)
        self.assertRedirects(self.client.get('/services/?section=telegram'),'/services/?collection=messaging')
        self.assertTrue(Product.objects.get(pk=self.product.pk).show_on_telegram)

    def test_only_previously_published_inactive_plans_can_keep_a_page(self):
        private=Product.objects.create(name='Reference draft',price=100,category=self.category,platform='ai',
                                       is_active=False,show_on_website=True)
        self.product.is_active=False;self.product.save(update_fields=['is_active'])
        self.assertContains(self.client.get(self.product.get_absolute_url()),'https://schema.org/OutOfStock')
        for url in (private.get_absolute_url(),f'/product-cover/{private.pk}.jpg'):
            self.assertEqual(self.client.get(url).status_code,404)
        self.assertNotContains(self.client.get('/sitemap.xml'),private.get_absolute_url())
        self.product.show_on_website=False;self.product.save()
        self.assertEqual(self.client.get(self.product.get_absolute_url()).status_code,404)

    def test_unbranded_public_product_has_local_cover(self):
        response=self.client.get(f'/product-cover/{self.product.pk}.jpg')
        self.assertEqual(response.status_code,200)
        self.assertEqual(response['Content-Type'],'image/jpeg')
        self.assertTrue(response.content.startswith(b'\xff\xd8'))

    def test_admin_permissions_and_confirmation(self):
        from .models import PriceReviewItem
        self.fetch()
        user=User.objects.create_user(username='source-test-admin',is_staff=True)
        user.user_permissions.add(Permission.objects.get(codename='change_sourceproduct',content_type__app_label='portal'))
        self.client.force_login(user)
        url='/admin/portal/sourceproduct/'
        data={'action':'approve_prices','_selected_action':[str(self.link.pk)]}
        self.client.post(url,data)
        self.product.refresh_from_db()
        self.assertEqual(self.product.price,1000)
        user.user_permissions.add(Permission.objects.get(codename='change_product',content_type__app_label='portal'))
        response=self.client.post(url,data)
        self.assertTemplateUsed(response,'admin/portal/sourceproduct/review.html')
        self.link.refresh_from_db()
        data.update(confirm='yes',**{'observed_'+str(self.link.pk):self.link.observed_at.isoformat()})
        response=self.client.post(url,data)
        self.assertEqual(response.status_code,302)
        self.product.refresh_from_db()
        self.assertEqual(self.product.price,1100)
        self.assertEqual(PriceReviewItem.objects.get(link=self.link).decision,'applied')

    def test_pending_list_button_commits_only_its_review_once_and_keeps_the_fixed_sale(self):
        from .models import Audit,PriceReviewItem,ProductSaleOverride
        self._tools_staff('change_product','change_sourceproduct')
        ProductSaleOverride.objects.create(product=self.product,units=1,amount=1651)
        other=Product.objects.create(name='Other plan',category=self.category,price=2400)
        other_link=SourceProduct.objects.create(source='premstore',external_id='12',product_id=other.pk,last_price=2400)
        self.rows.append(dict(self.rows[0],external_id='12',price=3000))
        result=self.fetch();rows=PriceReviewItem.objects.filter(batch_id=result['review_batch'])
        row=rows.get(link=self.link);url='/admin/portal/sourceproduct/?review_status__exact=pending'
        page=self.client.get(url);self.assertContains(page,'name="_dp_approve"',count=2)
        self.assertContains(page,'۱٬۶۵۱ تومان')
        # Checked boxes and the bulk dropdown must not change a single-button submission.
        data={'_dp_approve':str(row.pk),'action':'approve_prices','_selected_action':str(other_link.pk)}
        for _ in range(2):self.assertRedirects(self.client.post(url,data),url,fetch_redirect_response=False)
        self.product.refresh_from_db();self.link.refresh_from_db();other.refresh_from_db();row.refresh_from_db()
        self.assertEqual((self.link.review_status,self.product.price,self.product.fixed_sale,row.decision,row.final_sale),
                         ('applied',1100,1651,'applied',1651))
        self.assertEqual((other.price,rows.get(link=other_link).decision),(2400,''))
        self.assertContains(self.client.get(url),'name="_dp_approve"',count=1)
        self.assertEqual(Audit.objects.filter(action='source.price.apply').count(),1)

    def test_pending_list_cannot_apply_a_newer_observation_or_a_changed_product_from_an_old_button(self):
        from .models import Audit,PriceReviewItem
        user=self._tools_staff('view_product','view_sourceproduct')
        one=self.fetch()['review_batch']
        row=PriceReviewItem.objects.get(batch_id=one);url='/admin/portal/sourceproduct/?review_status__exact=pending'
        self.assertNotContains(self.client.get(url),'name="_dp_approve"')
        self.assertEqual(self.client.post(url,{'_dp_approve':row.pk}).status_code,404)
        user.user_permissions.add(*Permission.objects.filter(content_type__app_label='portal',codename__in=['change_product','change_sourceproduct']))
        self.rows[0]['price']=1250
        two=self.fetch()['review_batch'];fresh=PriceReviewItem.objects.get(batch_id=two)
        self.client.post(url,{'_dp_approve':row.pk})
        self.link.refresh_from_db();self.product.refresh_from_db()
        self.assertEqual((self.product.price,self.link.review_status,self.link.proposed_price),(1000,'pending',1250))
        # A manual price edit after the page loaded must also win.
        Product.objects.filter(pk=self.product.pk).update(price=1234)
        self.client.post(url,{'_dp_approve':fresh.pk})
        self.product.refresh_from_db();fresh.refresh_from_db()
        self.assertEqual((self.product.price,fresh.decision),(1234,'stale'))
        self.assertFalse(Audit.objects.filter(action='source.price.apply').exists())

    def test_single_group_basis_is_per_mapping_preserves_pack_and_freezes_older_observations(self):
        from .models import PriceReviewItem,ProductSaleOverride,Audit
        from .pricing import pricing_for
        self._tools_staff('change_product','change_sourceproduct')
        self.product.price_per=1000;self.product.save();self.link.source='denapanel';self.link.save()
        ProductSaleOverride.objects.create(product=self.product,units=1000,amount=350001)
        other=Product.objects.create(category=self.category,name='Member pack',price=50000,price_per=1000)
        SourceProduct.objects.create(product_id=other.pk,source='denapanel',external_id='12',last_price=50000)
        rows=[{'external_id':'11','price':300000,'price_per':1000,'available':True},
              {'external_id':'12','price':55000,'price_per':1000,'available':True}]
        def check():
            with patch('portal.price_sync.fetch_catalogue',return_value=rows):
                return PriceReviewItem.objects.get(link=self.link,batch_id=sync_source('denapanel')['review_batch'])
        old=check();url=f'/admin/prices/packs/{self.product.pk}/'
        for bad in ('۰','-۱','۱٫۵','۱۰۰٬۰۰۰٬۰۰۱'):
            self.assertIsNone(self.client.post(url,{'mode':'preview','units':bad}).context['preview'])
        selected=self.client.post(url,{'mode':'preview','units':'۱'}).context['preview']
        self.assertEqual((selected['before'],selected['after']),(351,350001))
        self.client.post(url,{'mode':'save','units':10,'proof':selected['proof']})  # wrong denominator
        self.product.refresh_from_db();self.assertEqual(self.product.price_per,1000)
        self.assertEqual(self.client.post(url,{'mode':'save','units':'۱','proof':selected['proof']}).status_code,302)
        self.client.post(url,{'mode':'save','units':'۱','proof':selected['proof']})
        self.product.refresh_from_db();self.link.refresh_from_db()
        self.assertEqual((self.product.price,self.product.fixed_sale,self.link.pack_override,self.link.review_status),
                         (1000,350001,1,'conflict'))
        self.assertEqual(pricing_for(self.product).quote(1).total,350001)
        self.assertEqual(Audit.objects.filter(action='product.pack.change').count(),1)
        self.client.post(f'/admin/prices/reviews/{old.batch_id}/',{'decision':'all'})
        old.refresh_from_db();self.assertEqual((old.units,old.decision),(1000,'stale'))
        fresh=check()
        self.assertEqual((fresh.previous_units,fresh.units,fresh.feed_units,fresh.sale_units,fresh.status),(1000,1,1000,1,'pending'))
        self.client.post('/admin/portal/sourceproduct/',{'_dp_approve':fresh.pk})
        self.product.refresh_from_db();other.refresh_from_db()
        self.assertEqual((self.product.price,self.product.price_per,self.product.fixed_sale,other.price_per),(300000,1,350001,1000))
        back=self.client.post(url,{'mode':'preview','basis':'feed'}).context['preview']
        self.client.post(url,{'mode':'save','basis':'feed','proof':back['proof']})
        self.link.refresh_from_db();self.product.refresh_from_db()
        self.assertEqual((self.link.pack_override,self.product.price_per,self.product.fixed_sale),(None,1000,350001))

    @override_settings(BOT_CONFIG={'telegram':{'admin_ids':[71,81]}})
    def test_pack_confirmation_is_private_bound_to_actor_and_requires_current_pricing(self):
        from django.core.exceptions import PermissionDenied
        from .models import OrderDelivery,PriceReviewItem
        from .telegram_reviews import telegram_action
        self._tools_staff('change_product')  # can't override a supplier denominator
        pk=self.fetch()['review_batch'];i=PriceReviewItem.objects.get(batch_id=pk)
        self.assertEqual(self.client.post(f'/admin/prices/packs/{self.product.pk}/',{'mode':'preview','units':10}).status_code,404)
        out=OrderDelivery.objects.filter(operation__reference=str(pk),operation__topic='price_review')
        out.update(state='sent',message_id=25)
        def click(action,uid=71):return telegram_action(uid,uid,'private',25,action)
        choose=f'pr:{pk}:1:uk:{i.pk}'
        preview=click(choose)
        confirm=preview['reply_markup']['inline_keyboard'][0][0]['callback_data']
        self.assertLessEqual(len(confirm.encode()),64)
        with self.assertRaises(PermissionDenied):telegram_action(71,71,'private',26,confirm)
        self.assertIn('پیش‌نمایش تازه',click(confirm,81)['text'])
        Product.objects.filter(pk=self.product.pk).update(price=1200)
        self.assertIn('پیش‌نمایش تازه',click(confirm)['text'])
        self.product.refresh_from_db();self.assertEqual(self.product.price_per,1)
        current=click(choose)['reply_markup']['inline_keyboard'][0][0]['callback_data']
        click(current);self.link.refresh_from_db();self.product.refresh_from_db()
        self.assertEqual((self.product.price_per,self.link.pack_override),(1000,1000))

    def test_inline_monitoring_respects_permissions_and_price_approval(self):
        self.fetch()
        user=User.objects.create_user(username='price-monitor',is_staff=True)
        user.user_permissions.add(*Permission.objects.filter(content_type__app_label='portal',
            codename__in=['change_sourceproduct','change_sourcesyncsettings']))
        self.client.force_login(user)
        def submit(obj,field,on):
            return self.client.post(f'/admin/portal/{obj._meta.model_name}/',
                                    {'_dp_state':f'{obj.pk}:{field}:{int(on)}'},HTTP_ACCEPT='application/json')
        for obj,field,on in [(self.link,'sync_enabled',False),(self.config,'enabled',True)]:
            self.assertEqual(submit(obj,field,on).status_code,404)
        user.user_permissions.add(Permission.objects.get(content_type__app_label='portal',codename='change_product'))
        for obj,field in [(self.link,'sync_enabled'),(self.config,'enabled')]:
            for on in (not getattr(obj,field),getattr(obj,field)):
                result=submit(obj,field,on)
                self.assertEqual(result.status_code,200,result.content)
                self.assertIs(getattr(type(obj).objects.get(pk=obj.pk),field),on)
        for obj,field in [(self.link,'available'),(self.config,'require_approval')]:
            self.assertEqual(submit(obj,field,False).status_code,400)
        self.config.refresh_from_db();self.link.refresh_from_db();self.product.refresh_from_db()
        self.assertTrue(self.config.require_approval and self.link.available)
        self.assertEqual((self.config.interval_minutes,self.link.proposed_price,self.link.review_status,self.product.price),
                         (60,1100,'pending',1000))

    @skipUnless(connection.vendor=='mysql','Requires real row locking')
    def test_parallel_state_requests_record_a_single_transition(self):
        from django.test import Client
        from .models import Audit
        user=User.objects.create_user(username='stock-editor',is_staff=True)
        user.user_permissions.add(Permission.objects.get(content_type__app_label='portal',codename='change_product'))
        self.client.force_login(user)
        cookie=self.client.cookies['sessionid'].value
        gate=Barrier(2,timeout=10)
        def send(_):
            close_old_connections()
            try:
                client=Client();client.cookies['sessionid']=cookie
                gate.wait()
                return client.post('/admin/portal/product/',{'_dp_state':f'{self.product.pk}:is_active:0'},
                                   HTTP_ACCEPT='application/json').status_code
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(send,range(2))),[200,200])
        self.product.refresh_from_db()
        self.assertFalse(self.product.is_active)
        self.assertEqual(Audit.objects.get(action='product.update').details,{'fields':['is_active'],'old':True,'new':False})

    @skipUnless(connection.vendor=='mysql','Requires real row locking')
    def test_concurrent_proposal_approval_applies_once(self):
        from .models import Audit
        self.fetch()
        gate=Barrier(2)
        pk=self.link.pk
        def approve(_):
            close_old_connections()
            gate.wait()
            try:
                return apply_proposal(pk)
            except BusinessError:
                return False
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(approve,range(2)))
        self.assertEqual(sum(results),1)
        self.assertEqual(Audit.objects.filter(action='source.price.apply').count(),1)


class SupplierParserTests(SimpleTestCase):
    def test_dena_table_preserves_category_units_and_limits(self):
        table=DenaTable()
        table.feed('<h5>گروه تست</h5><table><tr data-service-id="1" data-service-name="سرویس" data-category="2" data-status="1">'
                   '<td data-title="قیمت هر 1000 عدد">1,000&nbsp;تومان</td>'
                   '<td data-title="حداقل/حداکثر">5,000/100</td>'
                   '<td><span data-desc="شرح&lt;br&gt;تست"></span></td></tr></table>')
        self.assertEqual(table.rows[0]['category_name'],'گروه تست')
        self.assertEqual(table.rows[0]['cells']['حداقل/حداکثر'],'5,000/100')

    def test_client_rejects_arbitrary_hosts(self):
        from .supplier_clients import read_json
        with patch('portal.supplier_clients.requests.request') as request:
            with self.assertRaises(SupplierError):read_json('http://127.0.0.1/private')
            request.assert_not_called()
