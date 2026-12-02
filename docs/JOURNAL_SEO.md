# Magazine search settings

Open **مقاله‌ها → افزودن / ویرایش → سئو و نمایش در جست‌وجو**. A blank search title or
description uses the article title or summary. Overrides apply to the page head,
Open Graph and social cards, not the visible H1 or the magazine-card introduction.
The approximate result preview and character counts update before saving. The
focus-phrase check is an editorial aid, not a ranking score. Related phrases
accept Persian/ASCII separators, ignore duplicates and also appear in
`BlogPosting.keywords` and `article:tag`. Google does not use `meta keywords`
for rankings. The cover’s alt text can be overridden without replacing the image.

The canonical defaults to the article’s own HTTPS permalink, including Persian
slugs. An optional absolute HTTPS URL identifies another primary version; it
does not redirect a visitor or initiate a server request. Previously published
slugs remain read-only in the desk to preserve incoming links.

Publishing and indexing are separate: only published articles have public pages.
A published `noindex` article can still be read; it sends a robots directive and
is omitted from the sitemap. A page canonicalized to another URL is omitted
from the sitemap too. The publishing switch and ordinary saves record the time
of first publication; editing, unpublishing or republishing preserves it. Existing
published articles retain the date already shown to readers.
