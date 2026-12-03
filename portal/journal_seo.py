"""Editorial search settings. A canonical is a metadata hint, never a fetch or redirect."""
import re
import unicodedata
from urllib.parse import urlsplit,urlunsplit

from django.core.exceptions import ValidationError
from django.urls import NoReverseMatch
from django.utils.encoding import iri_to_uri
from .customer_copy import customer_text,partner_link

ORIGIN='https://dawnpanel.ir'
SEPARATORS=re.compile(r'[,،;؛\r\n]+')
LETTERS=str.maketrans({'ي':'ی','ى':'ی','ك':'ک','\u200c':' '})


def phrases(*values):
    seen=set();terms=[]
    for raw in values:
        for value in SEPARATORS.split(raw or ''):
            term=' '.join(value.split())
            key=' '.join(unicodedata.normalize('NFKC',term).translate(LETTERS).casefold().split())
            if key and key not in seen:
                terms.append(term);seen.add(key)
    return terms


def canonical_absolute(value):
    """Keep a human-readable input in the editor; encode the actual public IRI consistently."""
    try:
        parts=urlsplit(value);host=parts.hostname
        if (parts.scheme!='https' or not host or parts.username is not None or parts.password is not None or
                '#' in value or any(c.isspace() or ord(c)<32 or c in '\\<>"' for c in value)):
            raise ValueError
        netloc=f'[{host}]' if ':' in host else host.encode('idna').decode('ascii').lower()
        if parts.port not in (None,443):netloc+=f':{parts.port}'
        return iri_to_uri(urlunsplit(('https',netloc,parts.path or '/',parts.query,'')))
    except (UnicodeError,ValueError):
        raise ValidationError('نشانی کامل HTTPS صفحهٔ اصلی را بدون اطلاعات ورود، فاصله یا بخش # وارد کنید.') from None


def valid_canonical(value):
    canonical_absolute(value)


def post_seo(post):
    # Admin redisplays the bound instance when a different field or the URL
    # itself fails validation. Its read-only preview must still be renderable.
    try:local=ORIGIN+post.get_absolute_url() if post.slug else ORIGIN+'/blog/'
    except NoReverseMatch:local=ORIGIN+'/blog/'
    try:canonical=canonical_absolute(post.seo_canonical) if post.seo_canonical and not partner_link(post.seo_canonical) else local
    except ValidationError:canonical=local
    terms=phrases(customer_text(post.focus_keyword),customer_text(post.seo_keywords))
    return {'title':customer_text(post.seo_title or post.title),'description':customer_text(post.seo_description or post.summary),
            'url':local,'canonical':canonical,'self_canonical':canonical==local,
            'terms':terms,'keywords':', '.join(terms)}
