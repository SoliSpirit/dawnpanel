from datetime import timedelta
import csv
from importlib import import_module
from io import StringIO
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth.models import User,Permission
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test import Client,TransactionTestCase,override_settings
from django.urls import reverse
from django.utils import timezone

from .models import (Audit,Category,PriceReviewBatch,Product,ProductInventory,ProductSaleOverride,
                     SourceProduct,SourceSyncSettings,SupplierCatalogSnapshot,SupplierPlanPair)
from .price_sync import sync_source
from .pricing import pricing_for
from .review_queue import email_sheet
from .supplier_compare import product_comparison
from .supplier_clients import SupplierError
from .telegram_reviews import current_suppliers,detail_card


@override_settings(BOT_CONFIG={'telegram':{'admin_ids':[71]}},STORAGES={
    'default':{'BACKEND':'django.core.files.storage.FileSystemStorage'},
    'staticfiles':{'BACKEND':'django.contrib.staticfiles.storage.StaticFilesStorage'}})
class SupplierComparisonTests(TransactionTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with connection.schema_editor() as e:e.create_model(Category);e.create_model(Product)

    @classmethod
    def tearDownClass(cls):
        with connection.schema_editor() as e:e.delete_model(Product);e.delete_model(Category)
        super().tearDownClass()

    def setUp(self):
        Product.objects.all().delete();Category.objects.all().delete()
        self.p=Product.objects.create(category=Category.objects.create(name='اشتراک‌ها'),name='پلن من',price=1500)
        self.link=SourceProduct.objects.create(product_id=self.p.pk,source='premstore',external_id='11',last_price=1500)
        self.d=[dict(external_id='11',name='Premium Plus · ۳ ماهه',price=950_500,price_per=1000,available=True,
                     min_order=1,max_order=1000,url='/service/11/plus')]
        self.s=[dict(external_id='11',name='پریمیوم پلاس ۳ ماهه',price=1300,price_per=1,available=True,
                     min_order=1,max_order=1,url='/product/three/?attribute_plan=plus')]
        self.scan('denapanel');self.old=self.scan('premstore')
        self.url=reverse('admin:supplier_comparison',args=[self.p.pk])
        self.index=reverse('admin:supplier_pairs')

    def scan(self,s,**kwargs):
        with patch('portal.price_sync.fetch_catalogue',return_value=self.d if s=='denapanel' else self.s):
            return sync_source(s,**kwargs)

    def staff(self,*perms):
        user=User.objects.create_user(username='desk'+str(User.objects.count()),is_staff=True)
        user.user_permissions.set(Permission.objects.filter(content_type__app_label='portal',codename__in=perms))
        self.client.force_login(user)
        return user

    def preview(self,k='11'):
        return self.client.get(self.url,{'candidate':k})

    def save(self,action='confirm',k='11',**fields):
        ticket=self.preview(k).context['stamp']
        return self.client.post(self.url,{'stamp':ticket,'candidate':k,'action':action,**fields})

    def compare(self):
        self.link.refresh_from_db()
        return product_comparison(self.link)

    def test_unmapped_variation_can_be_compared_without_touching_primary_approval_stock_or_checkout(self):
        staff=self.staff('change_product','change_sourceproduct')
        ProductSaleOverride.objects.create(product=self.p,amount=2111,units=1)
        ProductInventory.objects.create(product=self.p,remaining=4)
        self.link.refresh_from_db()
        before=(self.link.review_status,self.link.proposed_price,self.link.observed_at)
        self.d+= [dict(self.d[0],external_id='22',name='Premium Plus · ۶ ماهه'),
                  dict(self.d[0],external_id='33',name='Premium Pro · ۳ ماهه')]
        self.scan('denapanel')
        self.assertFalse(SupplierPlanPair.objects.exists())
        response=self.client.get(self.url,{'q':'plus ٣'})
        self.assertEqual([k for k,_ in response.context['page']],['11'])
        self.assertContains(self.preview(),'پیشنهاد تطبیق')
        self.assertEqual(self.save().status_code,302)
        c=self.compare()
        self.assertEqual((c['common'],c['delta'],c['cheaper']),(1000,349500,'دناپنل'))
        self.assertEqual([o['normalized'] for o in c['offers']],[1300000,950500])
        self.assertTrue(c['limit_note'])
        self.assertEqual([o['source'] for o in c['offers']],['premstore','denapanel'])
        self.assertEqual([o['id'] for o in c['offers']],['11','11'])
        self.assertContains(self.client.get(self.index),'۳۴۹٬۵۰۰')
        self.assertContains(self.client.get(self.url),'۲٬۱۱۱')
        self.assertContains(self.client.get('/admin/portal/product/'),'منبع اصلی')
        self.assertContains(self.client.get(reverse('admin:portal_product_change',args=[self.p.pk])),'منبع اصلی: پریم‌استور')
        self.assertContains(self.client.get('/admin/portal/sourceproduct/'),self.url)
        self.assertEqual(Audit.objects.get(action='source.pair.confirm').actor,staff)
        self.assertEqual(SourceProduct.objects.count(),1)
        self.assertEqual((self.link.review_status,self.link.proposed_price,self.link.observed_at),before)
        self.p.refresh_from_db()
        self.assertEqual((self.p.price,self.p.price_per,self.p.fixed_sale,pricing_for(self.p).quote(1).total),(1500,1,2111,2111))
        self.assertEqual(ProductInventory.objects.get().remaining,4)
        self.save('remove');self.assertEqual(self.compare()['status'],'single')

    def test_conflicting_single_gift_pack_requires_basis_and_revalidates_on_title_or_feed_unit_change(self):
        self.staff('change_product','change_sourceproduct')
        self.d[0].update(max_order=1,price=1250);self.scan('denapanel')
        self.save()
        c=self.compare()
        self.assertEqual((c['status'],c['delta']),('basis',None));self.assertIn('۵۰ تومان کمتر',c['conditional'])
        self.save(basis_denapanel='۱');c=self.compare()
        self.assertEqual((c['common'],c['delta'],c['cheaper']),(1,50,'دناپنل'))
        self.assertEqual(c['offers'][1]['feed_units'],1000)
        self.d[0]['name']='Premium Plus · ۶ ماهه';self.scan('denapanel')
        self.assertEqual(self.compare()['status'],'identity')
        self.d[0].update(name='Premium Plus · ۳ ماهه',price_per=500);self.scan('denapanel')
        c=self.compare();self.assertEqual((c['status'],c['delta']),('basis',None))
        self.assertEqual(SourceProduct.objects.get().pack_override,None)

    def test_current_evidence_is_symmetric_and_archives_freeze_both_quotes(self):
        self.staff('change_product','change_sourceproduct')
        second=Product.objects.create(category=self.p.category,name='Dawn Dena',price=700,price_per=3)
        mapped=SourceProduct.objects.create(product_id=second.pk,source='denapanel',external_id='11',last_price=700,
                                            pack_override=3)
        self.scan('denapanel');self.save()
        c=self.compare();d=product_comparison(SourceProduct.objects.get(pk=mapped.pk))
        self.assertEqual((c['common'],c['delta'],c['cheaper']),(3,946600,'پریم‌استور'))
        self.assertEqual(d['offers'][0]['source'],'denapanel')
        self.assertEqual((d['delta'],d['cheaper']),(c['delta'],c['cheaper']))
        r=self.scan('premstore')
        b=PriceReviewBatch.objects.get(pk=r['review_batch']);frozen=b.supplier_comparisons[str(self.link.pk)]
        self.d[0]['price']=3900
        self.scan('denapanel',link_ids=[mapped.pk])
        self.assertEqual(SupplierCatalogSnapshot.objects.get(pk='denapanel').entries['11'][1],950500)
        c=self.compare();self.assertEqual((c['common'],c['delta'],c['cheaper']),(3,0,''))
        q=c['offers'][1];self.assertEqual((q['origin'],q['price']),('بررسی همین شناسه',3900))
        self.assertEqual(frozen['offers'][1]['price'],950500)
        self.assertContains(self.client.get(reverse('admin:price_review',args=[b.pk]),{'show':'all'}),'۹۴۶٬۶۰۰')
        exported=list(csv.reader(StringIO(email_sheet(b.pk)[1])))
        index=exported[0].index('قیمت اول برای تعداد یکسان')
        self.assertEqual(exported[1][index:index+2],['3900','950500'])
        self.assertIn('۹۴۶٬۶۰۰',exported[1][index+2])
        self.assertIn('۹۴۶٬۶۰۰',detail_card(b,b.items.get().pk,1,False)['text'])
        self.assertIn('برابر است',current_suppliers(self.p.pk,71,71,'private')['text'])
        old=self.client.get(reverse('admin:price_review',args=[self.old['review_batch']]),{'show':'all'})
        self.assertNotContains(old,'۹۴۶٬۶۰۰');self.assertContains(old,'مشاهدهٔ مقایسهٔ فعلی')
        self.d[0]['price']=4100;self.scan('denapanel')
        self.assertEqual(self.compare()['offers'][1]['origin'],'فهرست کامل')
        b.refresh_from_db();self.assertEqual(b.supplier_comparisons[str(self.link.pk)],frozen)

    def test_absent_sold_out_stale_and_failed_offers_have_no_cheapest_source(self):
        self.staff('change_product','change_sourceproduct');self.save()
        self.d[0].update(available=False,url='https://not-denapanel.invalid/service/11/')
        self.scan('denapanel');c=self.compare()
        self.assertEqual((c['status'],c['delta'],c['offers'][1]['url']),('unavailable',None,''))
        self.d[0]['available']=True;self.scan('denapanel')
        with patch('portal.price_sync.fetch_catalogue',side_effect=SupplierError('offline')):
            with self.assertRaises(SupplierError):sync_source('denapanel')
        self.assertTrue(self.compare()['offers'][1]['failed']);self.assertIsNone(self.compare()['delta'])
        SourceSyncSettings.objects.filter(source='denapanel').update(last_error='',last_success=timezone.now()-timedelta(hours=25))
        self.assertTrue(self.compare()['offers'][1]['stale']);self.assertIsNone(self.compare()['delta'])
        self.d=[dict(self.d[0],external_id='22')];b=PriceReviewBatch.objects.get(pk=self.scan('denapanel')['review_batch'])
        c=self.compare();self.assertEqual((c['status'],c['offers'][1]['price']),('missing',None))
        removed=b.changes.get(kind='removed')
        self.assertEqual(b.supplier_comparisons[f'e:{removed.pk}']['status'],'missing')

    def test_reads_and_mutations_require_staff_scope_and_an_unmodified_pair_preview(self):
        self.assertEqual(self.client.get(self.url).status_code,404)
        self.staff('view_product')
        self.assertIn(self.client.get(self.index).status_code,(403,404))
        self.assertNotContains(self.client.get('/admin/portal/product/'),'منبع اصلی')
        self.staff('view_product','view_sourceproduct')
        self.assertContains(self.preview(),'پیشنهاد تطبیق');self.assertFalse(self.preview().context['stamp'])
        self.assertEqual(self.client.post(self.url,{'action':'confirm','candidate':'11'}).status_code,404)
        user=self.staff('change_product','change_sourceproduct')
        form={'stamp':self.preview().context['stamp'],'action':'confirm','candidate':'11'}
        secure=Client(enforce_csrf_checks=True);secure.force_login(user)
        self.assertEqual(secure.post(self.url,form).status_code,403)
        self.d[0]['name']='Premium Plus · ۶ ماهه';self.scan('denapanel')
        self.client.post(self.url,form)
        self.assertFalse(SupplierPlanPair.objects.exists())
        self.assertEqual(self.preview('nonexistent').status_code,404)
        for args in [(24,24,'private'),(71,20,'private'),(71,71,'group')]:
            with self.assertRaises(PermissionDenied):current_suppliers(self.p.pk,*args)

    def test_identical_titles_are_suggestions_not_joins_and_competing_claims_do_not_replace_a_pair(self):
        self.staff('change_product','change_sourceproduct')
        self.d[0]['name']=self.s[0]['name'].replace('۳','3')
        self.scan('denapanel')
        self.assertContains(self.client.get(self.index),'پیشنهادهای بررسی')
        self.assertEqual(self.compare()['status'],'single')
        other=Product.objects.create(category=self.p.category,name='Other term',price=1600)
        SourceProduct.objects.create(product_id=other.pk,source='premstore',external_id='12',last_price=1600)
        self.s.append(dict(self.s[0],external_id='12',name='پریمیوم پلاس ۶ ماهه'))
        self.scan('premstore')
        other_url=reverse('admin:supplier_comparison',args=[other.pk])
        form={'action':'confirm','candidate':'11','stamp':self.client.get(other_url,{'candidate':'11'}).context['stamp']}
        self.save()
        self.client.post(other_url,form)
        self.assertEqual(SupplierPlanPair.objects.get().premstore_id,'11')
        self.assertNotContains(self.client.get(self.index),'پیشنهادهای بررسی')

    def test_reviewed_seed_requires_precise_supplier_identity_and_duration(self):
        feeds={}
        for s in ['denapanel','premstore']:
            feeds[s]=SupplierCatalogSnapshot.objects.get(pk=s)
        feeds['denapanel'].entries.update({'789':['⭐️ پرمیوم 3 ماهه ⭐️',4000,1000,True,''],
            '790':['⭐️ پرمیوم 12 ماهه ⭐️',5200,1000,True,'']})
        feeds['premstore'].entries.update({'291':['تلگرام پریمیوم (Telegram Premium) - ۳ ماهه',4100,1,True,''],
            '292':['تلگرام پریمیوم (Telegram Premium) - ۶ ماهه',5400,1,True,'']})
        for f in feeds.values():f.save()
        with connection.schema_editor() as editor:
            import_module('portal.migrations.0025_supplier_plan_pairs').reviewed_telegram_gifts(apps,editor)
        pair=SupplierPlanPair.objects.get()
        self.assertEqual((pair.denapanel_id,pair.premstore_id),('789','291'))
        p=Product.objects.create(category=self.p.category,name='Gift',price=2000)
        l=SourceProduct.objects.create(product_id=p.pk,source='premstore',external_id='291',last_price=2000)
        self.staff('change_product','change_sourceproduct');self.url=reverse('admin:supplier_comparison',args=[p.pk])
        self.assertEqual(product_comparison(l)['status'],'basis')
        self.save(k='789',basis_denapanel='1');self.assertEqual(product_comparison(l)['delta'],100)
        self.save(k='789');self.assertEqual(product_comparison(l)['status'],'basis')
