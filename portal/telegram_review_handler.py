"""Telegram transport for private supplier reports. Only the original receipt gets write controls."""
import asyncio
import logging
import re

from django.core.exceptions import PermissionDenied
from django.db import close_old_connections,OperationalError
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ReplyParameters
from telegram.error import BadRequest, TelegramError

from .notice_topics import recipients
from .pricing import BusinessError
from .review_queue import batch_url
from .telegram_reviews import current_suppliers, locate_review, requested_changes, telegram_action

logger=logging.getLogger('dawnpanel.reviews')
REPORT_CALLBACK=r'^(?:pr:|cd:|cr:|sc:[1-9][0-9]{0,15}$)'
_busy=set()


def _failure(stage,data,exc):
    # Neither Bot API exception messages (token-bearing URLs) nor raw updates belong in logs.
    m=re.match(r'(pr|cd|cr|sc):([0-9]{1,16})(?::|$)',data)
    reason=type(exc).__name__
    if isinstance(exc,OperationalError) and exc.args and type(exc.args[0]) is int:
        reason+=':'+str(exc.args[0])
    if isinstance(exc,BadRequest):
        for marker in ('query is too old','message to edit not found',"message can't be edited",
                       'message to be replied not found',"can't parse entities",'button_url_invalid'):
            if marker in str(exc).lower():
                reason+=': '+marker
                break
    logger.warning('Report callback %s failed: route=%s ref=%s error=%s',
                   stage,m[1] if m else '-',m[2] if m else '-',reason)


async def _ack(q,data,text=None,alert=False):
    try:await q.answer(text,show_alert=alert)
    except TelegramError as exc:_failure('ack',data,exc)


def _db(fn,*args):
    try:
        try:return fn(*args)
        except OperationalError as exc:
            # Only InnoDB's definite deadlock rollback is safe to retry. Never
            # replay an ambiguous connection failure or a supplier network call.
            if not (exc.args and exc.args[0]==1213 and fn is telegram_action and
                    len(args)==5 and re.fullmatch(r'pr:\d+:\d+:(?:approve[hpa]|reject[hpa]|all):\d+',args[-1])):
                raise
            close_old_connections()
            return fn(*args)
    finally:close_old_connections()


async def _feedback(bot,uid,data,text,*,report_link=True):
    m=re.match(r'(?:pr|cd|cr):([1-9][0-9]{0,15}):',data) if report_link else None
    kb=InlineKeyboardMarkup([[InlineKeyboardButton('مشاهدهٔ وضعیت در پنل',url=batch_url(m[1]))]]) if m else None
    try:await bot.send_message(chat_id=uid,text=text,reply_markup=kb,disable_notification=True)
    except TelegramError as exc:_failure('feedback',data,exc)


async def report_callback(update,context):
    q=update.callback_query;chat=update.effective_chat;user=update.effective_user
    data=q.data if isinstance(q.data,str) else ''
    if not (user and chat and chat.type=='private' and chat.id==user.id and user.id in recipients()
            and q.message and q.message.is_accessible and q.message.chat.id==user.id):
        await _ack(q,data,'گزارش را در گفتگوی خصوصی مدیر با ربات باز کنید.',True)
        return
    uid=user.id
    mid=q.message.message_id
    keys={(uid,mid)}
    if _busy.intersection(keys):
        await _ack(q,data,'درخواست قبلی همین پیام در حال انجام است.')
        return
    _busy.update(keys)
    stage='backend';payload={}
    try:
        # A late/failed spinner acknowledgement must not discard an authorized tap.
        await _ack(q,data,'در حال بررسی قیمت منبع…' if ':recheck' in data else None)
        if data.startswith('cr:'):
            mid,view=await asyncio.to_thread(_db,locate_review,uid,chat.id,chat.type,data)
            if (uid,mid) not in keys:
                if (uid,mid) in _busy:raise BusinessError('پیام اصلی در حال به‌روزرسانی است؛ کمی بعد دوباره باز کنید.')
                keys.add((uid,mid));_busy.add((uid,mid))
            payload=await asyncio.to_thread(_db,telegram_action,uid,chat.id,chat.type,mid,view)
        elif data.startswith('cd:'):
            payload=await asyncio.to_thread(_db,requested_changes,uid,data)
        elif m:=re.fullmatch(r'sc:([1-9][0-9]{0,15})',data):
            payload=await asyncio.to_thread(_db,current_suppliers,int(m[1]),uid,chat.id,chat.type)
        else:
            payload=await asyncio.to_thread(_db,telegram_action,uid,chat.id,chat.type,mid,data)
        stage='edit'
        kb=InlineKeyboardMarkup([[InlineKeyboardButton(**b) for b in row]
                                 for row in payload['reply_markup']['inline_keyboard']])
        try:
            await context.bot.edit_message_text(chat_id=uid,message_id=mid,text=payload['text'],reply_markup=kb,
                                                parse_mode=payload['parse_mode'],disable_web_page_preview=True)
        except BadRequest as exc:
            if 'message is not modified' not in str(exc).lower():raise
        if mid!=q.message.message_id:
            # Private bot DMs have no reliable public message permalink. A strict reply is
            # tappable in the client and carries no decision controls or new delivery grant.
            stage='pointer'
            await context.bot.send_message(chat_id=uid,text='برای بررسی قیمت، روی پیام نقل‌شده در بالای این پیام بزنید.',
                reply_parameters=ReplyParameters(message_id=mid,allow_sending_without_reply=False),disable_notification=True)
    except PermissionDenied as exc:
        _failure(stage,data,exc)
        await _feedback(context.bot,uid,data,'این دکمه برای این پیام یا دسترسی فعلی معتبر نیست. پیام اصلی گزارش را در گفتگوی خصوصی باز کنید.',report_link=False)
    except BusinessError as exc:
        await _feedback(context.bot,uid,data,str(exc))
    except Exception as exc:
        _failure(stage,data,exc)
        # The writer might already have committed. Never replay it to recover the UI.
        notice=payload.get('decision_notice','')
        hint={'edit':'تلگرام نتوانست پیام گزارش را به‌روز کند.','pointer':'پیام اصلی آماده است، اما ارجاع به آن ارسال نشد.'}.get(stage,'نتیجهٔ درخواست خوانده نشد.')
        await _feedback(context.bot,uid,data,(notice+'\n' if notice else '')+hint+' وضعیت را در پنل ببینید.')
    finally:_busy.difference_update(keys)
