"""Comparison navigation over the same published, priced SKUs as checkout."""
from .customer_copy import customer_text
from .models import ProductPageCopy
from .product_seo import plan_text
from .store_catalog import search_text


# Navigation labels only, not features or entitlements. Don't split a family
# or hide an unrecognized/new plan. Durations and delivery are SKU-specific.
_TIERS=(
    ('go','Go','گو'),('plus','Plus','پلاس'),('pro','Pro','پرو'),('codex','Codex','کدکس'),
    ('premium','Premium','پریمیوم'),('super','Super','سوپر'),('ultra','Ultra','اولترا'),
)


def comparison_context(family,selected):
    copies=ProductPageCopy.objects.only('product_id','intro').in_bulk([p.pk for p in family.plans])
    groups={key:{'key':key,'label':label,'rows':[]} for key,label,_ in _TIERS}
    groups['other']={'key':'other','label':'سایر پلن‌ها','rows':[]}
    tokens={word:key for key,label,fa in _TIERS for word in (label.lower(),fa)}
    rows=[];selected_intro=''
    for p in family.plans:
        name=customer_text((p.visual.plan_name if p.visual else '') or p.name)
        intro=plan_text(copies[p.pk].intro,p) if p.pk in copies else ''
        if p.pk==selected.pk:selected_intro=intro
        row={'plan':p,'name':name,'intro':intro}
        rows.append(row)
        first_word=search_text(name).partition(' ')[0]
        groups[tokens.get(first_word,'other')]['rows'].append(row)
    populated=[g for g in groups.values() if g['rows']]
    if len(rows)<4 or len(populated)<2:
        populated=[{'key':'all','rows':rows}]
    else:
        for group in populated:
            # family.plans is already sorted by availability and payable minimum.
            group['first']=group['rows'][0]['plan']
            group['active']=any(row['plan'].pk==selected.pk for row in group['rows'])
            group['entry']=selected if group['active'] else group['first']
    return {'groups':populated,'selected_intro':selected_intro}
