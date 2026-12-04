"""Delete historical report materializations, not supplier observations or merchant decisions."""
from datetime import timedelta
from hashlib import sha256
import json

from django.contrib import messages
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count,Max,Q
from django.shortcuts import redirect,render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from .models import Audit,ChatEmailDelivery,OperationNotice,OrderDelivery,PriceReviewBatch,PriceReviewItem,SourceChange
from .templatetags.ui import fa_number

SALT='portal.price-archive.cleanup.v1'


def may_clear(request,site):
    from .review_queue import allowed
    return request.user.has_perm('portal.purge_price_reports') and allowed(request,site)


def archive_plan(*,lock=False,expired_before=None,limit=None):
    from .review_queue import live_pending
    ready=PriceReviewBatch.objects.filter(ready=True)
    latest=ready.exclude(kind='refresh').order_by('-pk').values_list('pk',flat=True).first()
    old=ready.filter(pk__lt=latest) if latest is not None else ready.none()
    if expired_before:
        old=ready.exclude(pk=latest).filter(created_at__lt=expired_before)
    if lock:old=old.select_for_update()
    rows=list(old.only('pk','kind','created_at').order_by('pk'))
    kept=set();plan={'latest':latest,'rows':[],'protected':0,'quiet':0,'items':0,'applied':0,'rejected':0,
                     'undecided':0,'events':0,'drafts':0}
    if not rows:return plan
    refs=[str(b.pk) for b in rows]
    notices=OperationNotice.objects.filter(topic='price_review',reference__in=refs)
    kept.update(int(pk) for pk in notices.filter(prepared=False).values_list('reference',flat=True))
    for delivery in (OrderDelivery,ChatEmailDelivery):
        queued=delivery.objects.filter(operation__in=notices,state__in=('pending','sending','stopped'))
        kept.update(int(pk) for pk in queued.values_list('operation__reference',flat=True))
    for child,binding in ready.exclude(reply_binding__isnull=True).values_list('pk','reply_binding'):
        # A retained reply authorizes callbacks via its original delivery. Expired
        # children can age out first; never delete a root out from under a reply.
        kept.add(binding['root'])
        if not expired_before:kept.add(child)
    # Allow deletion of repeated undecided copies, but retain a working
    # approve/edit/reject card for each distinct live supplier proposal.
    live=live_pending().order_by()
    kept.update(live.values('link_id').annotate(last=Max('batch_id')).values_list('last',flat=True))
    # A newer ETA/refresh row can carry the same live observation without a
    # price alert. Keep the report whose original message offered the decision.
    kept.update(live.filter(sourcechange__notice='quote').values_list('batch_id',flat=True))
    plan['protected']=sum(b.pk in kept for b in rows)
    selected=[b for b in rows if b.pk not in kept][:limit]
    ids=[b.pk for b in selected]
    plan.update(rows=selected,quiet=sum(b.kind=='refresh' for b in selected))
    if ids:
        plan.update(PriceReviewItem.objects.filter(batch_id__in=ids).aggregate(items=Count('pk'),
            applied=Count('pk',filter=Q(decision='applied')),rejected=Count('pk',filter=Q(decision='rejected')),
            undecided=Count('pk',filter=Q(status='pending',decision=''))))
        plan.update(SourceChange.objects.filter(batch_id__in=ids).aggregate(events=Count('pk'),
            drafts=Count('pk',filter=Q(kind__in=('added','discovered'),item__isnull=True,draft_decision=''))))
    return plan


def summary(plan):
    return {**plan,'rows':[b.pk for b in plan['rows']]}


def proof(plan,user_id):
    return [user_id,sha256(json.dumps(summary(plan),sort_keys=True).encode()).hexdigest()]


def delete_plan(plan,*,actor):
    """Caller owns the transaction and has locked/revalidated the displayed plan."""
    data=summary(plan);ids=data['rows']
    if not ids:return 0
    for start in range(0,len(ids),100):
        PriceReviewBatch.objects.filter(pk__in=ids[start:start+100]).delete()
    Audit.objects.create(actor=actor,action='source.review.cleanup',object_ref=str(plan['latest'] or ''),
                         details={'mode':'manual' if actor else 'retention',**data})
    return len(ids)


@transaction.atomic
def prune_expired():
    plan=archive_plan(expired_before=timezone.now()-timedelta(days=30),lock=True,limit=10)
    return delete_plan(plan,actor=None)


@require_http_methods(['GET','POST'])
def cleanup(request,site):
    if not may_clear(request,site):raise PermissionDenied
    status=200
    if request.method=='POST':
        if request.POST.getlist('decision')!=['clear_archive'] or len(request.POST.getlist('stamp'))!=1:
            raise PermissionDenied
        with transaction.atomic():
            plan=archive_plan(lock=True)
            try:valid=signing.loads(request.POST['stamp'],salt=SALT,max_age=900)==proof(plan,request.user.pk)
            except signing.BadSignature:valid=False
            if valid:
                n=delete_plan(plan,actor=request.user)
                messages.success(request,f'{fa_number(n)} گزارش قبلی پاک شد.')
                return redirect('admin:price_reports_archive')
        status=409
    else:plan=archive_plan()
    return render(request,'admin/portal/archive_cleanup.html',{**site.each_context(request),
        'title':'پاک‌سازی بایگانی گزارش‌های منبع','plan':plan,'changed':status==409,
        'stamp':signing.dumps(proof(plan,request.user.pk),salt=SALT)},status=status)
