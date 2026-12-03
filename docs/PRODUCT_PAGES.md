# Storefront product pages

The public unit is the canonical **plan**, not the family's lowest-priced SKU.
An inactive but previously published plan can still have an indexable out-of-stock
page. Use the existing publication rules to change visibility; editing text does
not publish a product or change a redirect.

- In the product editor, **ویرایش عنوان، توضیح جست‌وجو و راهنمای خرید صفحه**
  opens a copy-only form protected by the same product change permission. The
  heading is used in the H1, title, breadcrumb and structured name. Editing it
  leaves the commercial name and URL alone.
- The intro is visible and supplies the default search/social description.
  An explicit `Product.seo_description` takes precedence. Optional `{min}` and
  `{pack}` in the heading, intro or buying note read the current order limits.
  Keep volatile prices and availability out of editorial text.
- A buying note can link to one published magazine guide; unpublishing a guide
  removes the link. Product pages never link to an editorial draft.
- Hero, image sitemap, social previews and structured data use the same selected
  full-size image. A custom alt can also be saved without uploading an image.
- Digital products and actual messaging services have different schema types.
  A priced offer is the current tax-inclusive checkout total for the minimum
  order, in IRR (10 × displayed toman). An out-of-stock amount, if known, is a
  display-only quote. A private restored order or checkout review has no offer
  markup.
