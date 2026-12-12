import json
import re
import struct
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase,override_settings


@override_settings(STORAGES={'default':{'BACKEND':'django.core.files.storage.FileSystemStorage'},
                            'staticfiles':{'BACKEND':'django.contrib.staticfiles.storage.StaticFilesStorage'}})
class BrandSEOTests(TestCase):
    @patch('portal.views.families',return_value=[])
    @patch('portal.views.home_features',return_value=([],False))
    def test_home_brand_identity_and_crawlability(self,_features,_families):
        response=self.client.get('/')
        self.assertContains(response,'دان‌پنل (DawnPanel) | خرید اشتراک')
        self.assertContains(response,'<link rel="canonical" href="https://dawnpanel.ir/">')
        self.assertContains(response,'index,follow,max-image-preview:large')
        self.assertContains(response,'href="/favicon.ico"')
        self.assertContains(response,'href="/favicon.png" type="image/png" sizes="192x192"')
        entities=[json.loads(raw) for raw in re.findall(
            r'<script type="application/ld\+json">(.*?)</script>',response.content.decode())]
        website=next(item for item in entities if item['@type']=='WebSite')
        organization=next(item for item in entities if item['@type']=='Organization')
        self.assertIn('DawnPanel',website['alternateName'])
        self.assertEqual(website['publisher']['@id'],organization['@id'])
        self.assertEqual(organization['logo'],'https://dawnpanel.ir/static/brand/dawn-horizon.svg')
        robots=self.client.get('/robots.txt').content.decode()
        self.assertNotIn('Disallow: /favicon',robots)
        self.assertIn('Sitemap: https://dawnpanel.ir/sitemap.xml',robots)

    def test_declared_favicon_matches_square_png(self):
        png=(Path(settings.BASE_DIR)/'public_icons/favicon.png').read_bytes()
        self.assertEqual(png[:8],b'\x89PNG\r\n\x1a\n')
        self.assertEqual(struct.unpack('>II',png[16:24]),(192,192))
