# Supplier catalogue and price controls

Full successful scans keep a per-source inventory of stable external IDs, including
unmapped ones. The report opens on supplier price/unit changes, arrivals, removals
and stock transitions. Its first scan uses known mappings for comparison and labels
previously unknown entries as discoveries. A missing ID is not an out-of-stock
quote. Targeted checks and failed fetches do not replace the full-feed snapshot.
In **تغییرات منبع**, eligible new/discovered offers have their own **تأیید و افزودن
پیش‌نویس** action. It creates just that supplier ID as a hidden, inactive draft,
using the displayed current feed terms. If its category is new, creating it
requires category-add permission; existing products are never overwritten.
If the supplier's spacing changed, the draft can reuse a unique existing
category with the same normalized name. Emoji and punctuation still distinguish
categories; ambiguous matches require review.
In **قیمت‌های منتظر تأیید**, **تأیید همین قیمت** applies only that observation
and preserves the merchant's current markup or fixed sale. Bulk approval is
available on the pending-price tab; it doesn't import supplier additions.
Each actionable report card offers **تأیید**, **ویرایش و تأیید**, and **رد**.
Opening the inline editor does not make a decision. Pending prices can be
confirmed with their current method, set to an exact pre-tax amount, or
confirmed with a new markup. Rejecting preserves the live sale. A new offer
can instead become an inactive draft with a merchant name, description and
optional fixed selling price, or be declined for that report without creating
a category/product. Supplier evidence remains independent of these edits.
Each changed ID gets one report entry with **all** changed public offer fields
and the previous/new values. This includes names, prices, quoted units, stock
transitions, order limits, plan/category, descriptions and validated source
page links, plus provider-specific terms such as sales and delivery estimates.
An ID present but unavailable is distinct from one absent from a successful
complete feed. A change of external ID is a removal and an addition, not an
inferred rename. Attributes absent from an older snapshot are baselined once.
Failed/incomplete scans never imply deletion.

Telegram/email receive one digest per check with new changes, according to
the recipient's channel settings. Pending proposals, daily freshness renewals,
repeated identical checks and baseline enrichment do not ring again. A single
changed ID can carry both a price/pack proposal and informational changes.
The digest's approval count, buttons, bulk confirmation and mail attachment
focus on the changed rows. All monitored products and older proposals remain
available on demand. A quiet Telegram recheck edits the initiating message;
only that subscriber and that original private delivery can act on the result.
Targeted checks record only their selected IDs. The next complete check still
records its full-feed delta, but does not send an already observed transition
a second time. Monitoring never applies a selling price or rewrites a SKU.
If a one-off check saw an intermediate price and the next full scan returns to
the previous full-feed state, the alert describes the intermediate change and
the archive labels the full-feed comparison as unchanged. If an offer is then
removed, its last targeted quote and its previous full-feed quote are retained
in their respective contexts. An unknown historical amount is not filled from
the current source price.

In the private bot `/panel`, **تغییرات منابع** browses report history natively.
**مدیریت محصولات → لیست محصولات** exposes fixed pre-tax prices and
local **موجودی قابل فروش** alongside the existing controls. Inventory is in order
units, shared between both checkouts: unlimited by default, zero to sell out.
Limited orders reserve on debit; cancellation returns a tracked deduction once.
Admin product pages use the same price/inventory controls. **مدیریت کامل سایت در
تلگرام** opens the existing staff dashboard as a Telegram Web App using the web
session/OTP and existing staff permissions.

### Comparing the two suppliers

**مقایسهٔ منابع** (`/admin/prices/suppliers/`) lists reviewed cross-supplier
offers. The primary supplier column in Products, the product editor, price
reviews and the private Telegram product card all lead to the comparison.
To add a pair, open a product's primary supplier, search the other full
catalogue by plan name or ID, check tier, term and delivery, and confirm.
An offer need not have a merchant SKU. A pair is symmetric, keyed by the two
supplier IDs; it doesn't merge products, redirect orders, affect availability,
change the approval source or price either checkout. Matching normalized
titles only produces suggestions. A changed supplier title requires review.

Quotes show each source's raw toman amount, advertised pack, stock, evidence
URL and check time. The later of the full scan and that ID's targeted check
wins. Failed, undated, missing, out-of-stock and >24h old evidence is not
ranked. Fresh comparable rates are scaled with integer arithmetic to the
least common multiple of the two pack sizes. A common pack is a rate
comparison, not necessarily an order within both suppliers' own limits.
The two optional basis fields on the comparison page affect only the
comparison. Otherwise it uses the source SKU's pack override, then the
published denominator. An explicit comparison basis needs review if the
published denominator changes.

Migration 0025 recognizes three inspected Telegram Premium username gifts
when those exact IDs, complete plan titles and pack sizes are present:
Dena 789/790/792 ↔ Premstore 291/292/293 (3/6/12 months). Dena labels the
column per 1,000 but allows exactly one gift per order. The pair displays the
raw amounts and a conditional one-gift comparison until an operator confirms
the effective basis. No merchant price or existing pack is altered.
Newly closed reports freeze comparison evidence for paired entries. Older
reports may link to today's comparison but do not retroactively acquire it.

## Product photos and Telegram visibility

The website uses full-width, wordless product illustrations. Local 480w and
960w WebPs in `static/artwork/product-gallery/` are selected via `srcset`;
the original large PNGs are not required on the server. Operator uploads take
precedence. Brand families have their own artwork, as do the individual
messaging services and native bot SKUs in `portal/service_art.py`. The bot uses
the same selection and sends a JPEG from a bounded in-memory cache. The
legacy `/product-cover/<id>.jpg` URLs still check website eligibility.
`scripts/build_product_covers.py --illustrations DIR [--key KEY]` exports
wordless `<key>.png` originals. Missing originals fail the build rather than
silently substituting the category image.

Telegram service rows are no longer eligible for public website listing, detail
or checkout. Existing rows, orders and bot visibility remain unchanged; Telegram
Premium sold as a standalone subscription is distinct and remains in the store.
Website imports skip publication of Telegram service rows; other eligible items
can still be published. Art in the bot is applied to products already enabled
there and does not change their availability.

## Storefront organization

The archive at `/admin/prices/reviews/archive/` includes **پاک‌سازی گزارش‌های قبلی…**.
Staff need report access and the `portal.purge_price_reports` permission. A preview
lists the exact older batches, including quiet checks, and counts approved,
rejected and undecided rows. Confirming deletes their report rows, not their SKUs,
current supplier observations, delivery receipts or audit trail. The latest visible
report, unfinished batches, outstanding/retryable deliveries, Telegram reply bindings
and a current card for each actionable price are protected. The 30-day retention
job uses the same protections; expired quiet-recheck children can age out before
their roots. An outdated confirmation cannot include a newly archived report.

Publishing and checkout use different scopes. An eligible published plan remains
on its canonical URL and in the sitemap when the supplier reports it unavailable
or omits it from a successful scan, when a merchant stops sales, or when local
inventory cannot fill the minimum order. Its page says **ناموجود**, its structured
offer is `OutOfStock`, and its last store price does not contribute to a family's
available minimum. Checkout rechecks stock even for an already-open review. Restocking
restores ordering at the same address. Explicit website/category hiding, Telegram-only
services and never-published drafts remain private. The bot's **توقف فروش محصول**
preserves the SKU, stock and order history.

Subscription plans with the same Premstore parent URL share one display card.
Cards and the detail page's plan picker are native keyboard-operable disclosures.
Opening a card reveals its order/plan links; choosing a plan opens its page.
The selected plan's URL is also the purchase form's action.
Known original merchant ChatGPT/Gemini/Claude plans share their brand's card only
when exactly one imported parent matches. Within those cards, the 18 native
ChatGPT/Gemini plans transcribed in `PLAN_REFERENCE.md` have reviewed Premstore
variation equivalents (`portal/catalog_aliases.py`). On the website we prefer
the supplier-linked SKU over its original copy, independently of price. Rubika's
two original heart-eyes services (#6/#8) likewise share one web listing.
No generic merging on similar names, prices, emoji, or duration occurs.

Old published mirror URLs temporarily redirect to the preferred plan; old reviews
remain bound to their original SKU and price. If only the native SKU is published,
it can appear on its own. A monitored out-of-stock equivalent cannot reappear on
the web through its mirror. Existing product rows, bot flags, artwork, supplier
mappings and historical order IDs are retained. Search and category filters
recognize eligible mirror names; the sitemap only lists the visible choices.

The curated presentation taxonomy lives in `portal/store_catalog.py`. Subscription
categories are separate from Telegram/Rubika/Eitaa/Bale services. Existing
category IDs and historical orders are not rewritten. The legacy `platform`,
numeric `category`, search and pagination links still work; `section` adds the
curated category filter. Counts refer to visible product families, not plans.
Minimum card prices use actual checkout totals for minimum order quantities.
Search includes words and reaction symbols. Persian and Arabic digit/letter
variants still match; flags and joined emoji such as ❤‍🔥 remain distinct.
Reference-import price rows and the known supplier checkout boilerplate are
rendered as storefront copy, without duplicating archived prices or sending
customers to another shop's panel. Original descriptions remain available in
management. Service-specific delivery hints for empty reference descriptions
use reviewed SKU/title/platform triples; they never assert speed or stock.

The storefront also supports `collection=subscriptions` and
`collection=messaging`. Available subcategories are scoped to the chosen
collection/platform, not to the current search or subcategory selection.
Product pages estimate variable-quantity totals using integer rounding; the
server always recalculates at review and again before debiting the wallet.
A guest can return to the same plan and quantity after login for up to 20
minutes. The shop asks for delivery information after login. If the previous
quantity is no longer orderable but the minimum is, the form explains the
reset. **اصلاح سفارش** reopens the authenticated customer's current review
with its quantity and destination, and requires a fresh confirmation.

## Tax and wallet totals

In product management, open **قیمت و تعداد → درصد مالیات**. Rates are per SKU:
0–100 percent, up to two decimal places. The product editor for a web mirror links
to the effective storefront SKU. An unset rate is zero. Migration 0013 adds managed
side tables without changing legacy tables or inferring tax on historical orders.

Web and Telegram use `portal/pricing.py`: convert currency and apply merchant
profit, ceil to whole toman for the pack, then ceil `pack × quantity / price_per`
for the order subtotal. Tax is computed **once per order**: ceil `subtotal ×
rate / 100`. The server stores the reviewed breakdown and rechecks it before
payment, including when the total is unchanged. The purchase transaction records
the subtotal, rate and tax with the wallet debit. A cancellation refunds the
stored inclusive total. Supplier price approval only changes the untaxed base.

After migration 0012, backfill the existing parent titles/descriptions:

```sh
python manage.py refresh_catalog_metadata
```

This command fetches the public Premstore catalogue but updates **only**
`SourceProduct.family_name` and `family_summary` for matching source IDs/URLs.
It does not import new products, apply prices, alter availability, change price
proposals or touch schedules. Re-running it refreshes these editorial fields;
do not run it after manual family-text edits unless replacement is intended.

Public catalogues come from fixed HTTPS endpoints on `denapanel.ir` and
`premstore.ir`. Responses have time/size/page limits, redirects are rejected,
and a malformed catalogue is rejected rather than treated as zero prices.
No supplier account, API secret, copied logo, or supplier checkout is used.

## Import

```sh
python manage.py migrate --noinput
python manage.py import_source_catalog --source premstore
python manage.py import_source_catalog --source denapanel
# After backup and checking fulfilment/terms:
python manage.py import_source_catalog --source premstore --apply --publish
python manage.py import_source_catalog --source denapanel --apply --publish
```

Without `--apply`, nothing is written. Without `--publish`, imports create
inactive drafts hidden from website and Telegram. Publication affects only new,
available products and only the website. Existing source associations are skipped,
not overwritten or republished. Stable source IDs prevent duplicate associations.
The importer still accepts a private snapshot path instead of `--source`.
Do not run multiple import commands concurrently.

Premstore variants become separate products using their own prices, plan labels
and descriptions, not the parent "from" price. Dena uses its explicitly labelled
price per 1,000 and maximum/minimum fields. Prices are integer toman. Unknown
currencies, fractional currency units, missing variants and inconsistent units
are rejected. Photos fall back to the existing DawnPanel illustrations.

Telegram service products remain ineligible on the website even with a source
association. Imported `other` products can be published on the web. Customers
use the existing DawnPanel checkout/wallet/gateway. **Orders are not automatically
sent to suppliers.** Source availability does not guarantee merchant fulfilment.
Descriptions and delivery requirements must be reviewed by the merchant.

## Admin workflow

The admin dashboard links to **تنظیمات دریافت قیمت** and **بررسی قیمت محصولات**.
Both source settings are created by migration, with scheduling OFF and approval
ON. Product managers can review proposals; senior managers can configure schedules.
Actions additionally require product-change permission and normal admin CSRF.

1. Select a source in settings and use "دریافت قیمت‌ها اکنون".
2. On the pending list, **تأیید و اعمال قیمت** applies the displayed proposal
   for that one product. The preview is per pack, before tax; clicking preserves
   its fixed selling price or existing markup and records the decision in its report.
   For several products select up to 50, then confirm the bulk action.
   Prices older than 24h cannot be applied; use **بررسی مجدد** to get a fresh proposal.
3. Turn scheduling on and set the interval (minimum 15 minutes).
4. Scheduled checks only propose prices; even older approval/threshold settings
   do not apply selling prices without an admin decision.
5. Disable synchronization on an individual source-product row to manage its
   price/availability manually. Manual product editing remains in Product admin.

The source price replaces only `Product.price`; existing profit percentage stays
unchanged. It is therefore a supplier-base price, not necessarily the final sales
price. Currency-priced products, changed quantity units, or product edits after
the proposal was fetched produce conflicts and are not overwritten.
Fetch/apply/reject events are audited.

In **بررسی قیمت محصولات**, the link under the last observed price opens the
supplier's product page: the selected variation at Premstore or the matching
service detail at Dena. The optional `item_url` is separate from the parent
`source_url` used to group plans in the storefront. Neither is fetched by the
monitor. An explicitly out-of-stock plan may still quote a price. A missing ID
in a valid catalogue is labelled separately; a failed response retains the
previous observation.

Use **بررسی مجدد** for one row, select checkboxes and choose the recheck action,
or use **بررسی مجدد همهٔ نتایج** for all pages of the current search/filter.
Each source is fetched once per operation. A manual recheck can observe a paused
item; it does not enable its schedule, apply a new sale price or postpone a
full scheduled run. Remaining stock/approval rules still apply.

**تنظیم مبنای قیمت** (source list, review card or product editor) controls how
many units one pack amount buys. For a single old group choose 1; for members
sold by the thousand choose 1000; other positive whole counts are supported.
The preview shows the payable minimum order before and after. Confirmation
keeps the amount per pack, any fixed sale, tax, order limits and channel flags.
For a linked SKU it also records that explicit interpretation of the supplier's
quote. Recheck to get a fresh proposal. Reports preserve the declared feed
unit, effective observation unit and old units separately. “Use supplier basis”
removes the override. No name-based update or historical repricing is performed.
The private Telegram review offers 1, 1000 and the supplier setting; the bot's
catalogue editor accepts a custom count. Both require the same price preview.

In either price monitoring or Products, click **سود فروش** on a row, or select
products and use **تنظیم درصد سود انتخاب‌ها**. Enter a percentage or `0` for no
markup. This sets the merchant's existing per-SKU percentage on the selected
products only, including native products without a supplier. Price proposals
with a pre-edit merchant baseline still require a fresh check.

Missing/unavailable supplier items retain the merchant's stored price but are
excluded from public purchasing while synchronization is enabled. A network error
retains last successful observations; no automatic deactivation is inferred
from an error. Rejected prices stay rejected until the source price changes.
Changing approval mode does not apply pending prices until another check occurs
or an operator explicitly approves them.

## Scheduler installation

After deploying code/migrations, as root:

```sh
install -m 644 /opt/dawnpanel/current/deploy/dawnpanel-prices.service /etc/systemd/system/dawnpanel-prices.service
install -m 644 /opt/dawnpanel/current/deploy/dawnpanel-prices.timer /etc/systemd/system/dawnpanel-prices.timer
systemctl daemon-reload
systemctl enable --now dawnpanel-prices.timer
```

The timer wakes every five minutes, but each source's persisted interval and
enabled flag determine whether it is fetched. No update thread runs in web
workers. A database lease prevents overlapping scheduled/manual fetches.

```sh
python manage.py sync_source_prices --due
python manage.py sync_source_prices --source premstore
systemctl status dawnpanel-prices.timer
journalctl -u dawnpanel-prices.service --no-pager -n 30
```

The supplier websites may change their API/HTML, block requests or cache prices;
failures require operator attention. This is a public-price importer, not a
guaranteed commercial supplier API or inventory fulfilment integration.
