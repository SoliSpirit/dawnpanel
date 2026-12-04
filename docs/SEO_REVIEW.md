# DawnPanel technical SEO and accessibility review — 2026-10-21

## Category discovery and Search Console — 2026-11-27

Previously, the Rubika/Eitaa/Bale links and most subscription categories were filtered
URLs marked `noindex` and canonicalized to the whole shop. Public, populated sections
now have HTML landing pages at `/services/category/<section>/` (AI keeps `/ai/`).
They include a Persian heading and buying guidance, plan links, a self-canonical,
CollectionPage data and breadcrumbs. A simple old `?section=…` link redirects
permanently; search/sort/filter combinations and empty listings are not indexing
targets. Pagination is self-canonical. The sitemap includes live categories, public
plans and indexable articles. There is no change to eligibility for private or
Telegram-only inventory.

**Owner handoff:** add the URL-prefix property `https://dawnpanel.ir/` at
<https://search.google.com/search-console/>. For HTML-tag verification, set only
the `content` value Google issues as `DAWN_GOOGLE_SITE_VERIFICATION` in the web
environment, restart the web service, then click **Verify**. With management access
to the property, submit `sitemap.xml` under **Sitemaps**. Use URL Inspection for
the homepage and key categories; check the Pages and Performance reports for
indexing, queries and clicks. A valid sitemap or a successful live URL check is not
confirmation that the site is already indexed or at a particular rank.

Scope: server-rendered home, catalog/AI, product, article and legal pages; private account/admin exclusions. This review does not claim Search Console ownership, confirmed Google indexing, rankings or a guaranteed Lighthouse score.

## Changes

- `/admin/` is the sole management route. Unauthenticated, inactive, non-staff and staff without admin permissions receive404; model-level permission denials also become404. The previous `/manage/` route is removed. Authorized requests retain CSRF and model permissions. Private account, chat and admin responses are no-store and noindex.
- Paginated unfiltered catalog/blog pages have self-canonical `?page=N` and distinct titles. Invalid, repeated or out-of-range page numbers return 404 instead of repeating a real page. Article slug variants matched by the database redirect to the stored local permalink. Search/filter pages remain noindex with their base canonical. Canonical HTTPS www traffic redirects to the apex while preserving path/query. Sitemap includes only published products/articles and real image URLs.
- Product offers use the actual minimum-order price from checkout, in IRR, without invented ratings or discounts. Article schema now includes its displayed image and mainEntityOfPage. Product/article breadcrumbs and homepage Organization/logo added. JSON-LD text remains escaped against HTML/script injection.
- Article covers are stable per article; cards, article body, metadata and sitemap use the same cover family with day/night companions. Product, article and AI cards have480px responsive sources. Brand-category SVGs are original representative icons, not supplied official brand artwork.
- Desktop decorative React Bits/GSAP/Lenis bundle loads after interaction and idle time, and is omitted on coarse-pointer/reduced-motion devices. Existing visible text is never hidden by delayed entrances. All functional content and links remain server-rendered.
- Fingerprinted static files receive one-year immutable caching; unversioned files retain a shorter cache. Existing scoped HTTPS/HSTS settings remain; no blind preload/subdomain or Trusted Types enforcement was introduced.
- Light-theme small-text contrast improved; announcement bar darkened; link underlines, distinct accessible link labels, larger touch targets and keyboard focus retained. Local Lighthouse before responsive-image changes reported accessibility100, SEO100, best practices100; production results must be recorded separately.

## Reference guidance

- [Google canonical URLs](https://developers.google.com/search/docs/crawling-indexing/consolidate-duplicate-urls)
- [Google product structured data](https://developers.google.com/search/docs/appearance/structured-data/product-snippet)

## Web signup and profile data

After a successful phone OTP, a new web customer has 15 minutes to submit first and last names, Iranian national code and Jalali birth date. The verified session is still anonymous until the account and profile are saved together. Returning web customers go straight to their destination; customers registering from a product resume the selected plan. Email, province and city remain optional in the account profile.

Names use the account owner's Django user; Jalali date input converts to a Gregorian date for storage. The national-code checksum validates format only, not identity. The code is encrypted with Fernet using a separate private server key; it is not repopulated in HTML, exposed in admin lists or written into audit values. Owners can replace/delete it. Preserve the private key in protected backups; rotation requires a planned decrypt/re-encrypt migration.
