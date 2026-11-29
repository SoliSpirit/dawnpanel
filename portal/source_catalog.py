"""Validate the locally captured supplier catalogue before any database writes."""
import html
import re
from html.parser import HTMLParser
from urllib.parse import unquote
from .source_links import product_page


DENA_PRICE_PER = 1000
DENA_PRICE_COLUMN = f'قیمت هر {DENA_PRICE_PER} عدد'
DIGITS=str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٬','01234567890123456789,')


def dena_basis(header):
    m=re.fullmatch(r'قیمت هر ([1-9][0-9]*|[1-9][0-9]{0,2}(?:,[0-9]{3})+) عدد',
                   ' '.join(header.translate(DIGITS).split()))
    if m and len(m[1])<=12 and (n:=int(m[1].replace(',','')))<=100_000_000:return n
    return None


def prem_details(product,entry,variant):
    """Public offer terms only, excluding cart actions and dynamic request URLs."""
    def labels(rows,field):
        return '، '.join(sorted({' '.join(str(r.get(field) or '').split()) for r in rows if r.get(field)}))
    cart=entry.get('add_to_cart') or {};prices=entry['prices']
    return {'regular_price':prices.get('regular_price'),'sale_price':prices.get('sale_price'),'on_sale':entry.get('on_sale'),
            'parent_id':product.get('id'),'product_type':product.get('type'),
            'product_description':' '.join(plain_text(product.get('description')).split()),
            'rating':product.get('average_rating'),'reviews':product.get('review_count'),
            'purchasable':entry.get('is_purchasable'),'backorder':entry.get('is_on_backorder'),
            'remaining':entry.get('low_stock_remaining'),'single':entry.get('sold_individually'),'sku':entry.get('sku') or '',
            'limits':' / '.join(str(cart.get(k,'—')) for k in ('minimum','maximum')),'multiple':cart.get('multiple_of'),
            'images':'، '.join(str(im.get('src','')).split('?')[0] for im in (entry.get('images') or product.get('images') or [])),
            'categories':labels(product.get('categories',[]),'name'),'brands':labels(product.get('brands',[]),'name'),
            'tags':labels(product.get('tags',[]),'name'),'attributes':labels((variant or {}).get('attributes',[]),'value')}


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_endtag(self, tag):
        if tag in {'p','h2','h3','li','div'}:
            self.parts.append('\n')

    def handle_starttag(self, tag, attrs):
        if tag == 'br':
            self.parts.append('\n')


def plain_text(value):
    parser = PlainText()
    parser.feed(html.unescape(value or ''))
    return ''.join(parser.parts).strip()


def catalogue_rows(snapshot):
    result = []
    products = snapshot['premstore']['products']
    variation_rows = snapshot['premstore']['variations']
    variants = {row['id']: row for row in variation_rows}
    if len(variants) != len(variation_rows):
        raise ValueError('Duplicate variant identifiers')
    for product in products:
        if product.get('type') not in {None, 'simple', 'variable'}:
            raise ValueError('Unsupported supplier product type')
        children = product.get('variations', [])
        if product.get('type') == 'variable' and not children:
            raise ValueError('Variable product has no identifiable plans')
        entries = [(variants[item['id']], item) for item in children] if children else [(product, None)]
        for entry, variation in entries:
            prices = entry['prices']
            if (prices.get('currency_code') != 'IRT' or prices.get('currency_minor_unit',0) != 0
                    or not str(prices.get('price', '')).isascii()
                    or not str(prices.get('price', '')).isdigit()):
                raise ValueError('Unsupported or missing Premstore price')
            price = int(prices['price'])
            if not 0 < price <= 100_000_000_000:
                raise ValueError('Invalid Premstore price')
            label = ''
            if variation:
                if entry.get('parent',product['id']) != product['id']:
                    raise ValueError('Variant belongs to a different product')
                labels = []
                for attr in variation.get('attributes', []):
                    value = attr.get('value', '')
                    for group in product.get('attributes', []):
                        for term in group.get('terms', []):
                            if term['slug'] == value:
                                value = term['name']
                    labels.append(unquote(value))
                label = ' - '.join(labels)
                if not label:
                    raise ValueError('Variant has no plan label')
            categories = product.get('categories', [])
            category = categories[0]['name'] if categories else 'اشتراک‌ها'
            stock = entry.get('is_in_stock')
            if type(stock) is not bool:
                raise ValueError('Missing or invalid Premstore stock status')
            parent_url = product_page('premstore', product.get('permalink'))
            result.append({
                'source': 'premstore', 'external_id': str(entry['id']),
                'category': html.unescape(category),
                'name': html.unescape(product['name']) + (' - ' + label if label else ''),
                'price': price, 'price_per': 1, 'min_order': 1, 'max_order': 1,
                'url': parent_url, 'item_url': product_page('premstore', entry.get('permalink')) or parent_url,
                'available': stock,
                'description': plain_text(entry.get('description') or product.get('short_description')),
                'platform': 'ai' if category == 'هوش مصنوعی' else 'other',
                'plan_name': label[:80],
                'family_name': html.unescape(product['name']),
                'family_summary': plain_text(product.get('short_description')),
                'public_details':prem_details(product,entry,variation),
            })
    for entry in snapshot['denapanel']['services']:
        cells = entry['cells']
        columns=[(n,v) for k,v in cells.items() if (n:=dena_basis(k))]
        if len(columns)!=1:raise ValueError('Missing or ambiguous Dena price basis')
        basis,quoted=columns[0]
        price_match = re.fullmatch(r'(\d+|\d{1,3}(?:,\d{3})+)\s*تومان',quoted.translate(DIGITS))
        limits_match = re.fullmatch(r'([\d,]+)/([\d,]+)', cells.get('حداقل/حداکثر', '').translate(DIGITS))
        if not price_match or not limits_match:
            raise ValueError('Invalid Dena service price or limits: ' + entry['id'])
        maximum, minimum = (int(value.replace(',', '')) for value in limits_match.groups())
        price = int(price_match[1].replace(',', ''))
        if not 0 < price <= 100_000_000_000 or not 0 < minimum <= maximum <= 100_000_000:
            raise ValueError('Invalid Dena service values: ' + entry['id'])
        if entry.get('status') not in ('0','1'):
            raise ValueError('Missing or invalid Dena stock status')
        url = product_page('denapanel', entry.get('url'), entry['id'])
        result.append({
            'source': 'denapanel', 'external_id': entry['id'],
            'category': entry.get('category_name') or 'خدمات تلگرام ' + entry['category_id'],
            'name': entry['name'], 'price': price, 'price_per': basis,
            'min_order': minimum, 'max_order': maximum, 'url': url, 'item_url': url,
            'available': entry.get('status') == '1',
            'description': plain_text(entry.get('description')),
            'platform': 'telegram', 'plan_name': '',
            'public_details':{'category_id':str(entry['category_id']),
                              'eta':next((v for k,v in cells.items() if k.startswith('زمان تقریبی')),'')},
        })
    keys = [(row['source'], row['external_id']) for row in result]
    if len(keys) != len(set(keys)):
        raise ValueError('Duplicate supplier identifiers')
    return result
