import hashlib,hmac,secrets,re,uuid
from datetime import timedelta
from decimal import Decimal
import requests
from django.conf import settings
from django.db import transaction,connection
from django.db.models import F,Q
from django.utils import timezone
from django.contrib.auth.models import User
from django.views.decorators.debug import sensitive_variables
from .models import *
from .pricing import BusinessError, ceil_div, pricing_for


class DependencyError(BusinessError):
    def __init__(self,dependency,message):
        super().__init__(message)
        self.dependency=dependency


@transaction.atomic
def decide_bot_receipt(receipt_id, admin_id, *, amount=None, reject_reason=None):
    """Claim, credit and record a card receipt in one database transaction."""
    with connection.cursor() as cursor:
        cursor.execute('SELECT user_id,amount,status,payment_tracking_code FROM receipts WHERE id=%s FOR UPDATE',[receipt_id])
        row=cursor.fetchone()
        if not row or row[2]!='pending':
            raise BusinessError('این رسید قبلاً بررسی شده است.')
        uid,declared,_,tracking=row
        if reject_reason is not None:
            cursor.execute("UPDATE receipts SET status='rejected',admin_id=%s,reject_reason=%s,processed_at=NOW() WHERE id=%s",
                           [admin_id,str(reject_reason)[:2000],receipt_id])
            Audit.objects.create(action='receipt.reject',object_ref=str(receipt_id),
                                 details={'telegram_admin_id':admin_id})
            return uid,0,tracking
        amount=int(declared if amount is None else amount)
        if not 0<amount<=100_000_000:
            raise BusinessError('مبلغ شارژ نامعتبر است.')
        wallet=LegacyUser.objects.select_for_update().get(pk=uid)
        wallet.balance+=amount
        wallet.total_payments+=amount
        wallet.save(update_fields=['balance','total_payments'])
        Ledger.objects.create(user_id=uid,amount=amount,type='deposit',
                              description='تأیید رسید کارت به کارت',payment_tracking_code=tracking)
        cursor.execute("UPDATE receipts SET status='approved',admin_id=%s,charge_amount=%s,processed_at=NOW() WHERE id=%s",
                       [admin_id,amount,receipt_id])
        Audit.objects.create(action='receipt.approve',object_ref=str(receipt_id),
                             details={'telegram_admin_id':admin_id,'amount':amount})
        return uid,amount,tracking

def normalize_phone(value):
    value=str(value).translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩','01234567890123456789'))
    value=re.sub(r'[\s()\-]','',value)
    if value.startswith('+98'): value='0'+value[3:]
    elif value.startswith('0098'): value='0'+value[4:]
    elif value.startswith('98'): value='0'+value[2:]
    if not re.fullmatch(r'09[0-9]{9}',value): raise BusinessError('شماره موبایل معتبر وارد کنید.')
    return value

def digest(value): return hmac.new(settings.SECRET_KEY.encode(),str(value).encode(),hashlib.sha256).hexdigest()

def rate_limit(key,limit,seconds):
    now=timezone.now()
    with transaction.atomic():
        row,_=RateBucket.objects.get_or_create(key=digest(key),defaults={'expires_at':now+timedelta(seconds=seconds)})
        row=RateBucket.objects.select_for_update().get(pk=row.pk)
        if row.expires_at<=now: row.count=0;row.expires_at=now+timedelta(seconds=seconds)
        if row.count>=limit: return False
        row.count+=1;row.save();return True

def request_otp(phone,session,ip):
    phone=normalize_phone(phone)
    if not all([rate_limit('sms-minute:'+phone,1,60),rate_limit('sms-day:'+phone,6,86400),rate_limit('sms-ip:'+ip,15,3600)]): raise BusinessError('تعداد درخواست‌ها زیاد است. کمی بعد تلاش کنید.')
    code=str(secrets.randbelow(900000)+100000)
    otp=OTP.objects.create(phone=phone,code_hash=digest(code),session_hash=digest(session),expires_at=timezone.now()+timedelta(minutes=5))
    cfg=settings.BOT_CONFIG.get('sms_ir',{})
    try:
        r=requests.post('https://api.sms.ir/v1/send/verify',json={'mobile':phone,'templateId':cfg['verify_template_id'],'parameters':[{'name':'Code','value':code}]},headers={'x-api-key':cfg['api_key']},timeout=12)
        r.raise_for_status()
        if r.json().get('status')!=1: raise ValueError('SMS rejected')
    except (requests.RequestException,ValueError,KeyError):
        otp.consumed=True;otp.save(update_fields=['consumed'])
        raise DependencyError('sms','ارسال پیامک انجام نشد. دوباره تلاش کنید.') from None
    return otp

def verify_otp(otp_id,code,session):
    with transaction.atomic():
        otp=OTP.objects.select_for_update().filter(pk=otp_id).first()
        if not otp or otp.consumed or otp.attempts>=5 or otp.expires_at<timezone.now() or not hmac.compare_digest(otp.session_hash,digest(session)): return None
        otp.attempts+=1
        valid=hmac.compare_digest(otp.code_hash,digest(code))
        if valid: otp.consumed=True
        otp.save(update_fields=['attempts','consumed'])
        return otp.phone if valid else None

class RegistrationRequired(BusinessError):
    """Verified phone with no web account; no user or wallet has been committed."""


@sensitive_variables()
@transaction.atomic
def login_account(phone,campaign_id=None,*,identity=None):
    if identity is None:
        user=User.objects.select_for_update().filter(username=phone).first()
    else:
        candidate,_=User.objects.get_or_create(username=phone)
        user=User.objects.select_for_update().get(pk=candidate.pk)
    if user and not user.is_active: raise BusinessError('حساب غیرفعال است.')
    account=Account.objects.filter(user=user).first() if user else None
    if account and identity is not None:
        # Another session may have finished registration. Never apply an old form as an edit.
        raise BusinessError('این حساب قبلاً ساخته شده است. با شماره موبایل وارد شوید.')
    if not account:
        matches=list(LegacyUser.objects.select_for_update().filter(phone_number=phone,is_verified=True)[:2])
        if len(matches)>1: raise BusinessError('این شماره به چند حساب متصل است؛ با پشتیبانی تماس بگیرید.')
        if matches and matches[0].is_banned: raise BusinessError('دسترسی حساب محدود شده است. با پشتیبانی تماس بگیرید.')
        if identity is None:raise RegistrationRequired
        from .profile import encrypt_national_code
        user.first_name,user.last_name=identity['first_name'],identity['last_name']
        if matches: legacy=matches[0]
        else: legacy=LegacyUser.objects.create(user_id=-secrets.randbits(61)-1,full_name=user.get_full_name()[:255],phone_number=phone,is_verified=True,referral_code=secrets.token_hex(12))
        account=Account.objects.create(user=user,phone=phone,legacy_id=legacy.pk,birth_date=identity['birth_date'],
                                       national_code_encrypted=encrypt_national_code(identity['national_code']))
        Audit.objects.create(actor=user,action='account.register',object_ref=str(account.pk))
        if campaign_id:
            Campaign.objects.filter(pk=campaign_id,active=True).update(registrations=F('registrations')+1)
        user.set_unusable_password()
    if LegacyUser.objects.get(pk=account.legacy_id).is_banned: raise BusinessError('دسترسی حساب محدود شده است.')
    if settings.OWNER_PHONE and phone==settings.OWNER_PHONE:
        user.is_staff=True;user.is_superuser=True
    user.save()
    return user

def web_stock_hold():
    from .catalog_aliases import unavailable_mirrors
    unavailable=SourceProduct.objects.filter(sync_enabled=True,available=False).values('product_id')
    return (Q(is_active=False) | Q(pk__in=unavailable) | unavailable_mirrors() |
            Q(inventory__remaining__lt=F('min_order')))


def public_products():
    """Order candidates, not an index of published pages. Verify the actual quantity under lock."""
    from .publication import website_scope
    return website_scope().exclude(web_stock_hold())

def bot_products():
    unavailable=SourceProduct.objects.filter(sync_enabled=True,available=False).values('product_id')
    return Product.objects.filter(is_active=True,category__is_active=True,show_on_telegram=True).exclude(pk__in=unavailable)

def price_for(product,quantity):
    pricing=pricing_for(product)
    return pricing.quote(quantity).total,pricing.pack


def _charge_order(wallet, product, quantity, target, quoted_total, quoted_breakdown, channel):
    """Both callers hold the wallet and product locks in an atomic transaction."""
    pricing=pricing_for(product)
    quote=pricing.quote(quantity)
    quote.check_review(quoted_total,quoted_breakdown)
    if product.need_link and not target.strip(): raise BusinessError('لینک یا شناسه سفارش را وارد کنید.')
    if len(target)>1500: raise BusinessError('اطلاعات سفارش بیش از حد طولانی است.')
    if wallet.balance<quote.total: raise BusinessError('موجودی کافی نیست. ابتدا کیف پول را شارژ کنید.')
    wallet.balance-=quote.total;wallet.save(update_fields=['balance'])
    order=Order.objects.create(tracking_code='DWN-'+secrets.token_hex(8).upper(),user=wallet,
        product_id=product.pk,product_name=product.name,target_link=target,quantity=quantity,
        unit_price=ceil_div(pricing.pack,pricing.price_per),total_price=quote.total)
    if pricing.stock is not None:
        if not ProductInventory.objects.filter(product_id=product.pk,remaining__gte=quantity).update(remaining=F('remaining')-quantity):
            raise BusinessError('موجودی محصول برای این تعداد کافی نیست.')
        OrderInventoryDebit.objects.create(order=order,product_id=product.pk,quantity=quantity)
    OrderAmounts.objects.create(order=order,subtotal=quote.subtotal,tax_percent=quote.tax_percent,tax_amount=quote.tax_amount)
    from .finance import snapshot_cost
    snapshot_cost(order,product,pricing)
    event=OrderEvent.objects.create(order=order,channel=channel)
    Ledger.objects.create(user=wallet,amount=-quote.total,type='withdraw',description=f'خرید {event.get_channel_display()}: {order.tracking_code}')
    return order

@transaction.atomic
def place_order(account,product_id,quantity,target,key,quoted_total,quoted_breakdown=None):
    # Lock the wallet first: serializes retries, bot purchases and concurrent website purchases.
    wallet=LegacyUser.objects.select_for_update().get(pk=account.legacy_id)
    if wallet.is_banned or not wallet.is_verified: raise BusinessError('حساب مجاز به ثبت سفارش نیست.')
    checkout,created=Checkout.objects.get_or_create(key=key,defaults={'account':account})
    if checkout.account_id!=account.pk: raise BusinessError('درخواست سفارش نامعتبر است.')
    if checkout.order_id: return Order.objects.get(pk=checkout.order_id)
    p=public_products().select_for_update().filter(pk=product_id).first()
    if not p: raise BusinessError('این محصول اکنون ناموجود یا خارج از فروش است.')
    from .catalog_aliases import preferred_for_checkout
    if preferred_for_checkout(p):
        raise BusinessError('پلن مرجع این محصول تغییر کرده است. سفارش را در صفحهٔ فعلی دوباره بررسی کنید.')
    order=_charge_order(wallet,p,quantity,target,quoted_total,quoted_breakdown,'web')
    checkout.order_id=order.pk;checkout.save(update_fields=['order_id'])
    return order

@transaction.atomic
def change_order(actor,order_id,status,note,*,telegram_admin_id=None):
    order=Order.objects.select_for_update().get(pk=order_id)
    if order.status in ['completed','cancelled','rejected']: raise BusinessError('این سفارش قبلاً نهایی شده است.')
    if status not in ['confirmed','completed','cancelled']: raise BusinessError('وضعیت نامعتبر است.')
    if status=='confirmed' and order.status!='pending':raise BusinessError('این سفارش دیگر منتظر تأیید نیست.')
    if status=='cancelled':
        wallet=LegacyUser.objects.select_for_update().get(pk=order.user_id)
        wallet.balance+=order.total_price;wallet.save(update_fields=['balance'])
        Ledger.objects.create(user=wallet,amount=order.total_price,type='refund',description=f'بازگشت سفارش {order.tracking_code}')
        debit=OrderInventoryDebit.objects.filter(order_id=order.pk).first()
        if debit and Product.objects.select_for_update().filter(pk=debit.product_id).exists():
            ProductInventory.objects.filter(product_id=debit.product_id).update(remaining=F('remaining')+debit.quantity)
        order.cancel_reason=note
    elif status=='completed':
        order.completed_at=timezone.now();order.completion_message=note
        LegacyUser.objects.filter(pk=order.user_id).update(total_purchases=F('total_purchases')+order.total_price)
    order.status=status;order.save()
    details={'status':status,'note':note}
    if telegram_admin_id is not None:details['telegram_admin_id']=telegram_admin_id
    Audit.objects.create(actor=actor,action='order.status',object_ref=str(order.pk),details=details)
    return order

def zarin_config():
    c=settings.BOT_CONFIG['zarinpal']; base='https://sandbox.zarinpal.com' if c['sandbox'] else 'https://payment.zarinpal.com'
    return c,base

def start_payment(account,amount):
    if amount<1000 or amount>100000000: raise BusinessError('مبلغ شارژ باید بین ۱٬۰۰۰ و ۱۰۰٬۰۰۰٬۰۰۰ تومان باشد.')
    if LegacyUser.objects.get(pk=account.legacy_id).is_banned: raise BusinessError('حساب محدود شده است.')
    c,base=zarin_config();attempt=PaymentAttempt.objects.create(account=account,amount=amount)
    try:
        r=requests.post(base+'/pg/v4/payment/request.json',json={'merchant_id':c['merchant'],'amount':amount*10,'callback_url':'https://dawnpanel.ir/payment/verify/','description':'شارژ کیف پول دان پنل','metadata':{'mobile':account.phone}},timeout=20)
        r.raise_for_status();data=r.json()['data']
        if data.get('code')!=100 or not re.fullmatch(r'[A-Za-z0-9]{20,50}',data.get('authority','')): raise ValueError()
        authority=data['authority']
        with transaction.atomic():
            with connection.cursor() as cur:
                cur.execute("INSERT INTO zarinpal_transactions (user_id,amount,authority,status,payment_tracking_code) VALUES (%s,%s,%s,'pending',%s)",[account.legacy_id,amount,authority,secrets.token_hex(5)])
            attempt.authority=authority;attempt.status='pending';attempt.save()
        return base+'/pg/StartPay/'+authority
    except (requests.RequestException,KeyError,ValueError):
        attempt.status='failed';attempt.save(update_fields=['status'])
        raise DependencyError('gateway_start','درگاه پرداخت در دسترس نیست. کمی بعد تلاش کنید.') from None

@transaction.atomic
def verify_payment(authority):
    if not re.fullmatch(r'[A-Za-z0-9]{20,50}',authority or ''): raise BusinessError('شناسه پرداخت نامعتبر است.')
    with connection.cursor() as cur:
        cur.execute('SELECT id,user_id,amount,status,ref_id,payment_tracking_code FROM zarinpal_transactions WHERE authority=%s FOR UPDATE',[authority]); rows=cur.fetchall()
        if len(rows)!=1: raise BusinessError('پرداخت یافت نشد.')
        pk,uid,amount,status,ref,tracking=rows[0]
        if status in ['verified','completed']: return amount,ref
        if status not in ['pending','checking']: raise BusinessError('این پرداخت قابل تایید نیست.')
        c,base=zarin_config()
        try:
            r=requests.post(base+'/pg/v4/payment/verify.json',json={'merchant_id':c['merchant'],'authority':authority,'amount':amount*10},timeout=20);r.raise_for_status();data=r.json().get('data',{})
        except (requests.RequestException,ValueError): raise DependencyError('gateway_verify','تایید درگاه موقتاً ممکن نیست؛ دوباره این صفحه را باز کنید.') from None
        if data.get('code') not in [100,101]: raise BusinessError('درگاه هنوز پرداخت را تایید نکرده است.')
        ref=str(data.get('ref_id',''))
        if not ref: raise BusinessError('شماره مرجع دریافت نشد.')
        cur.execute("UPDATE zarinpal_transactions SET status='verified',ref_id=%s,verified_at=NOW() WHERE id=%s",[ref,pk])
        cur.execute('UPDATE users SET balance=balance+%s,total_payments=total_payments+%s WHERE user_id=%s',[amount,amount,uid])
        Ledger.objects.create(user_id=uid,amount=amount,type='deposit',description='شارژ درگاه؛ مرجع '+ref,payment_tracking_code=tracking)
        cur.execute("UPDATE zarinpal_verification_queue SET status='completed' WHERE authority=%s",[authority])
        cur.execute('SELECT referrer_id FROM referrals WHERE referred_user_id=%s',[uid]);row=cur.fetchone()
        if row:
            cur.execute("SELECT setting_value FROM bot_settings WHERE setting_key='referral_percent'");setting=cur.fetchone()
            percent=Decimal(setting[0] if setting else str(settings.BOT_CONFIG['business']['commission_percent']))
            commission=int(Decimal(amount)*percent/100)
            if 0<commission<=amount:
                cur.execute('UPDATE users SET balance=balance+%s,income=income+%s,subsets_commission=subsets_commission+%s WHERE user_id=%s',[commission,commission,commission,row[0]])
                cur.execute('UPDATE referrals SET total_commission=total_commission+%s WHERE referred_user_id=%s',[commission,uid])
                Ledger.objects.create(user_id=row[0],amount=commission,type='commission',description='پورسانت شارژ '+tracking)
        PaymentAttempt.objects.filter(authority=authority).update(status='verified')
        return amount,ref


@transaction.atomic
def place_bot_order(uid,product_id,quantity,target,quoted_total,quoted_breakdown=None):
    wallet=LegacyUser.objects.select_for_update().get(pk=uid)
    if wallet.is_banned or not wallet.is_verified: raise BusinessError('حساب مجاز به ثبت سفارش نیست.')
    p=bot_products().select_for_update().filter(pk=product_id).first()
    if not p: raise BusinessError('محصول در تلگرام در دسترس نیست.')
    o=_charge_order(wallet,p,quantity,str(target or ''),quoted_total,quoted_breakdown,'telegram')
    return o.pk,o.tracking_code


@transaction.atomic
def redeem_gift(account,code):
    from .gift_targets import ELIGIBILITY
    code=str(code).strip().upper()
    if not re.fullmatch(r'[A-Z0-9_-]{1,50}',code): raise BusinessError('کد هدیه نامعتبر است.')
    gift=GiftCode.objects.select_for_update().filter(code=code,is_active=True).first()
    if not gift or gift.amount<=0: raise BusinessError('کد هدیه پیدا نشد یا غیرفعال است.')
    wallet=LegacyUser.objects.select_for_update().get(pk=account.legacy_id)
    if wallet.is_banned: raise BusinessError('حساب محدود شده است.')
    if gift.max_uses and gift.used_count>=gift.max_uses: raise BusinessError('ظرفیت کد هدیه تکمیل شده است.')
    conditions={'min_referrals':('subsets_count >= %s',[gift.target_value]),'min_purchases':('total_purchases >= %s',[gift.target_value]),'high_referrals':('subsets_count > %s',[gift.target_value]),'high_purchases':('total_purchases > %s',[gift.target_value])}
    if gift.target_type=='all': condition,params='1=1',[]
    elif gift.target_type in conditions: condition,params=conditions[gift.target_type]
    elif gift.target_type in ELIGIBILITY: condition,params=ELIGIBILITY[gift.target_type],[]
    else: raise BusinessError('شرایط کد هدیه قابل بررسی نیست؛ با پشتیبانی تماس بگیرید.')
    with connection.cursor() as cur:
        cur.execute('SELECT user_id FROM users WHERE user_id=%s AND ('+condition+')',[wallet.pk]+params)
        if not cur.fetchone(): raise BusinessError('شما در گروه مجاز این کد هدیه نیستید.')
        cur.execute('SELECT id FROM gift_code_uses WHERE gift_code_id=%s AND user_id=%s',[gift.pk,wallet.pk])
        if cur.fetchone(): raise BusinessError('قبلاً از این کد هدیه استفاده کرده‌اید.')
        cur.execute('INSERT INTO gift_code_uses (gift_code_id,user_id,amount) VALUES (%s,%s,%s)',[gift.pk,wallet.pk,gift.amount])
    wallet.balance+=gift.amount;wallet.consumed_gift+=gift.amount;wallet.save(update_fields=['balance','consumed_gift'])
    gift.used_count+=1;gift.save(update_fields=['used_count'])
    Ledger.objects.create(user=wallet,amount=gift.amount,type='gift',description='کد هدیه '+gift.code)
    return gift.amount


@transaction.atomic
def verify_bot_phone(uid,code):
    if uid<=0: raise BusinessError('شناسه تلگرام نامعتبر است.')
    with connection.cursor() as cur:
        cur.execute('SELECT phone_number,verification_code,(expires_at>NOW()),verification_attempts FROM phone_verification_codes WHERE user_id=%s FOR UPDATE',[uid])
        state=cur.fetchone()
        if not state or not state[2] or state[3]>=5 or not hmac.compare_digest(str(state[1] or ''),digest(code)): return False
        phone=normalize_phone(state[0])
        dst=LegacyUser.objects.select_for_update().get(pk=uid)
        if dst.is_banned: raise BusinessError('حساب مسدود است.')
        if normalize_phone(dst.phone_number)!=phone: raise BusinessError('شماره درخواست تغییر کرده است؛ کد جدید دریافت کنید.')
        account=Account.objects.select_for_update().filter(phone=phone).first()
        permitted=[uid]+([account.legacy_id] if account else [])
        if LegacyUser.objects.filter(phone_number=phone,is_verified=True).exclude(pk__in=permitted).exists(): raise BusinessError('این شماره به حساب دیگری متصل است؛ با پشتیبانی تماس بگیرید.')
        if account and account.legacy_id!=uid:
            if account.legacy_id>0: raise BusinessError('این شماره به حساب تلگرام دیگری متصل است.')
            src=LegacyUser.objects.select_for_update().get(pk=account.legacy_id)
            if src.is_banned or normalize_phone(src.phone_number)!=phone: raise BusinessError('اتصال حساب نیازمند بررسی پشتیبانی است.')
            for field in ['balance','total_payments','total_purchases','income','subsets_count','subsets_commission','consumed_gift']:
                setattr(dst,field,getattr(dst,field)+getattr(src,field))
            tables=set(connection.introspection.table_names())
            refs={'orders':['user_id'],'transactions':['user_id'],'zarinpal_transactions':['user_id'],'zarinpal_verification_queue':['user_id'],'star_payments':['user_id'],'receipts':['user_id'],'support_messages':['user_id'],'referrals':['referrer_id','referred_user_id'],'gift_code_uses':['user_id'],'lottery_runs':['winner_id'],'phone_verification_request_logs':['user_id'],'phone_verification_codes':['user_id'],'user_verification':['user_id']}
            for table,columns in refs.items():
                if table in tables:
                    for column in columns: cur.execute('UPDATE `'+table+'` SET `'+column+'`=%s WHERE `'+column+'`=%s',[uid,src.pk])
            user_columns={c.name for c in connection.introspection.get_table_description(cur,'users')}
            for column in ['referrer_id','pending_referrer_id']:
                if column in user_columns:
                    cur.execute('UPDATE users SET `'+column+'`=%s WHERE `'+column+'`=%s',[uid,src.pk])
                    cur.execute('UPDATE users SET `'+column+'`=NULL WHERE user_id=%s AND `'+column+'`=%s',[uid,uid])
            if 'referrals' in tables:
                cur.execute('DELETE FROM referrals WHERE referrer_id=%s AND referred_user_id=%s',[uid,uid])
                cur.execute('SELECT COUNT(*) FROM referrals WHERE referrer_id=%s',[uid]);dst.subsets_count=cur.fetchone()[0]
            if src.referral_code: ReferralAlias.objects.update_or_create(code=src.referral_code,defaults={'legacy_id':uid})
            ReferralAlias.objects.filter(legacy_id=src.pk).update(legacy_id=uid)
            account.legacy_id=uid;account.save(update_fields=['legacy_id'])
            cur.execute('DELETE FROM users WHERE user_id=%s',[src.pk])
        dst.is_verified=True;dst.phone_number=phone;dst.save()
        cur.execute('UPDATE phone_verification_codes SET verification_code=NULL,last_code=NULL,expires_at=NULL,verification_attempts=0 WHERE user_id=%s',[uid])
        return True
