import re
from django import template
from django.utils.html import format_html, format_html_join
from portal.customer_copy import customer_text,partner_link

register=template.Library()
INLINE=re.compile(r'\*\*([^*\n]+)\*\*|\[([^\]\n]+)\]\((https?://[^\s)]+)\)')

def inline(text):
    parts=[]
    pos=0
    for token in INLINE.finditer(text):
        parts.append(customer_text(text[pos:token.start()]))
        if token[1]:
            parts.append(format_html('<strong>{}</strong>',customer_text(token[1])))
        else:
            label=customer_text(token[2])
            parts.append(label if partner_link(token[3]) else
                         format_html('<a href="{}" rel="noopener noreferrer">{}</a>',token[3],label))
        pos=token.end()
    parts.append(customer_text(text[pos:]))
    return format_html_join('', '{}', ((part,) for part in parts))

@register.filter
def article_body(text):
    blocks=[]
    for block in re.split(r'\n\s*\n',text.replace('\r\n','\n').strip()):
        if not block:continue
        for line in block.splitlines():
            if line.startswith('## '):blocks.append(format_html('<h2>{}</h2>',inline(line[3:])))
            elif line.startswith('### '):blocks.append(format_html('<h3>{}</h3>',inline(line[4:])))
            else:blocks.append(format_html('<p>{}</p>',inline(line)))
    return format_html_join('\n','{}',((block,) for block in blocks))
