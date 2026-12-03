"""Names of operational partners are useful in staff tools, not in sales copy.

Work on plain display text, before HTML escaping. Never apply this to delivery
credentials, payment destinations, user input, supplier evidence or stored rows.
"""
import re
from urllib.parse import unquote

_JOIN=r'[\t \u200c\u200dـ_-]*'
_PARTNERS=(
    (r'nobitex\.(?:ir|net|market)|nerkhara\.com',
     rf'nobi{_JOIN}tex|nerkh{_JOIN}ara|نوب[یي]{_JOIN}ت[کك]س|نرخ{_JOIN}[آا]را','مرجع نرخ'),
    (r'premstore\.ir|denapanel\.ir|license-market\.ir|faralicense\.ir',
     rf'prem{_JOIN}store|dena{_JOIN}panel|license{_JOIN}market|fara{_JOIN}license|پر[یي]م{_JOIN}استور|دنا{_JOIN}پنل|لا[یي]سنس{_JOIN}مار[کك]ت|فرا{_JOIN}لا[یي]سنس','فروشگاه همکار'),
    (r'zarinpal\.(?:com|ir)',rf'zarin{_JOIN}pal|زر[یي]ن{_JOIN}پال','درگاه پرداخت'),
    (r'sms\.ir',rf'اس{_JOIN}ام{_JOIN}اس{_JOIN}(?:دات{_JOIN})?[آا][یي]{_JOIN}[آا]ر','سامانهٔ پیامک'),
)
# Consume the whole source URL in plain copy, including subdomain and path.
_URL_PREFIX=r'(?<![a-z0-9.-])(?:(?:https?:)?//)?(?:[a-z0-9-]{1,63}\.)*'
_URL_TAIL=r'(?::\d+)?(?:[/?#][^\s<>"\'\])»،؛]*)?'
_REFERENCES=tuple((re.compile(f'{_URL_PREFIX}(?:{hosts}){_URL_TAIL}|{names}',re.IGNORECASE),label)
                  for hosts,names,label in _PARTNERS)


def customer_text(value):
    text='' if value is None else str(value)
    for pattern,label in _REFERENCES:
        text=pattern.sub(label,text)
    return text


def partner_link(url):
    """Omit operational links in editorial copy; never synthesize an href."""
    text=unquote(url)
    return any(pattern.search(text) for pattern,_ in _REFERENCES)
