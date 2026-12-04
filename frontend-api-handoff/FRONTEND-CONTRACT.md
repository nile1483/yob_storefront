# Frontend Contract

Every endpoint the Angular storefront uses, as the backend actually implements
it today. Paths are dotted Frappe RPC paths called at
`/api/method/<dotted.path>`.

Read `README.md` first for the envelope model.

---

## 1. Authentication & session

### `POST yob_auth.api.auth.login_with_password` — **PUBLIC**

```json
{ "application": "STOREFRONT", "username": "buyer@example.com", "password": "…" }
```

All three fields are **mandatory**; omitting one is a `TypeError` → 500, not a
clean validation error.

Success returns `data.authenticated`, the profile context, and `csrf_token`.
`Set-Cookie` delivers **`sid` as HttpOnly**.

**Rate limit:** 10 attempts per 300 s keyed on username, counted *before*
authentication — successful logins consume the budget too. Exceeding it returns
429, which can look like a bad password. Budget your dev/test logins.

### `POST yob_auth.api.auth.request_otp` / `login_with_otp` — **PUBLIC**

`request_otp(application, identifier, method)` → `login_with_otp(challenge_id, otp)`.

### `GET yob_auth.api.auth.get_session_context` — authenticated

Query: `application`. Returns the current session/profile context and a
`csrf_token`. Use it to re-hydrate after a reload.

### `POST yob_auth.api.auth.logout` — authenticated

No body. Requires CSRF.

### Session rules for the frontend

- **Never read, store, or send `sid` yourself.** It is HttpOnly and browser-managed.
- Send `X-Frappe-CSRF-Token` on **every non-GET authenticated** call.
- Authenticated calls must traverse the edge proxy that sets
  `X-YOB-Original-Host`; a direct origin call answers 403
  `application_access_denied` even with a valid cookie.

---

## 2. Catalog — all authenticated

| Endpoint | Method | Params |
|---|---|---|
| `catalog.get_categories` | GET | `parent_slug` (optional) |
| `catalog.get_category` | GET | `slug`, `qty` (default 1) |
| `catalog.get_item` | GET | `slug`, `qty` (default 1) |
| `catalog.resolve_variant` | GET | `template`, `attributes` (JSON object), `qty` (default 1) |
| `catalog.get_category_filters` | GET | `scope_value` (category slug) |
| `catalog.get_browse_categories` | GET | — |
| `catalog.get_product_suggestions` | GET | `search` |
| `cms.get_menu` | GET | `menu_key` |
| `cms.get_page` | GET | `slug` |
| `cms.get_route_content` | GET | `route_key` |
| `cms.get_config` | GET | — |

`qty` exists because pricing is quantity-dependent — the server returns the
price *for that quantity*, including any quantity-break pricing rule.

**Units — read these, never compute them.** `catalog.get_item` and
`catalog.get_items` price in the **selling UOM ERPNext resolves** for the item
(`sales_uom` when the merchant set one, otherwise the stock UOM). The buyer never
picks a unit and never sends one; they send quantity only.

| Field | Meaning | Example |
|---|---|---|
| `uom` | what the buyer's quantity is counted in — **show it beside the quantity** | `Strip` |
| `stock_uom` | what stock is counted in | `Nos` |
| `conversion_factor` | ERPNext's factor between them | `10` |
| `stock_qty` | this quantity in stock units | `20` |

So a quantity of `2` renders as **"2 Strips"**, and `rate` is per Strip. Do **not**
multiply, divide or convert anything client-side: if you need "2 Strips (20 Nos)",
use `stock_qty`. `catalog.get_items` rows carry `uom` and `conversion_factor`
alongside `stock_uom` for the same reason — a card showing only `stock_uom` would
label a per-Strip price as per-Nos.

### Navigation, filters and content (Phase 25C)

**`cms.get_menu(menu_key)`** returns a published tree, at most two levels:

```jsonc
{"key":"main","label":"Main Menu","items":[
  {"label":"Tools","type":"group","destination":null,"children":[
    {"label":"Power Tools","type":"storefront_category","children":[],
     "destination":{"type":"storefront_category","target":"power-tools",
                    "href":"/catalog/power-tools","external":false,
                    "open_in_new_tab":false}}]}]}
```

A node is published only if the menu, the item, its parent **and its destination**
still resolve — a disabled category or unpublished page silently removes the item,
and a group left with no children goes too. Render `destination: null` as
non-clickable. Ordering is the merchant's; do not re-sort.

**Destinations** are normalised everywhere — menu items, image banners, carousel
slides and promo cards all use the identical shape. `type` is one of `home`,
`catalog`, `all_products`, `storefront_category`, `storefront_page`, `product`,
`external_url`; `target` is a **public slug**, never a database id. `href` is
ready to use for every type except **`storefront_page`, which is always `null`** —
the dynamic page route is `/pages/:slug`, so build `/pages/${target}` on the
client. The backend stores no route by design.

**`home`, `catalog` and `all_products` are FIXED routes** — `/`, `/catalog` and
`/products`. They carry a **null `target`**, an `href` no merchant can edit, and
`external: false`. Nothing to look up and nothing to validate, so they never
project as `null`.

`all_products` is new in **3.11.0**: a merchant picks the `All Products` menu type
and gets `/products`, with the button's wording still entirely theirs. Handle it
exactly like `catalog` — the only difference is the route.

**Switch on `external`, never on `type`.** An `external_url` destination is not
necessarily external: the merchant Menu has always accepted a single-leading-slash
internal route (`/products`, `/account`) as well as an absolute `http(s)` URL, and
a route projects with `external: false` and `href` equal to the route — use the
SPA router for it. Only `external: true` should become a plain anchor.
Scheme-relative (`//example.com`) and unsafe targets project as `null`, exactly as
before.

That generic capability is **unchanged** by the `all_products` type. A menu
configured before 3.11.0 with `/products` in an External URL still arrives as
`{type:"external_url", href:"/products", external:false}` and must keep working;
`all_products` is the tidier way to express the same destination, not a
replacement. Both land on the same page, so a buyer cannot tell them apart.

**`catalog.get_category_filters(scope_value)`** returns the facets for a category:

```jsonc
{"filters":[{"key":"voltage","label":"Voltage",
             "values":[{"key":"230v","label":"230V"},{"key":"415v","label":"415V"}]}]}
```

Only that category's own Filter Set — never a parent's — and only values actually
present on its products. **No counts.** A category with no Filter Set answers
`{"filters": []}`; render no facet UI.

**Filtering the listing.** Send the keys back to `catalog.get_items`:

```
GET …catalog.get_items?scope_type=category&scope_value=power-tools
      &storefront_filters=%7B%22voltage%22%3A%5B%22230v%22%5D%7D
```

Values inside one filter are **OR**-ed, different filters are **AND**-ed. The
selection is part of the cursor: **re-fetch from page one whenever the selection
changes** — a cursor replayed under a different selection answers
`cursor_invalid`. Reordering or duplicating values does not change the query.
`filters` remains reserved and still answers `unsupported_filters`.

**`cms.get_page(slug)`** returns ordered, discriminated blocks:

```jsonc
{"slug":"about-us","title":"About Us","blocks":[
  {"type":"image_banner","desktop_image":"/files/b.png","alt_text":"…",
   "desktop_height_px":400,"destination":{…}},
  {"type":"rich_text","title":"…","html":"<p>…</p>","text_alignment":"center"},
  {"type":"banner_carousel","auto_play":true,"interval_ms":4000,"slides":[…]},
  {"type":"promo_grid","cards_per_row":3,"cards":[…]},
  {"type":"product_grid","category":"power-tools","card_type":"square",
   "item_limit":12,"items":[ …ListingCard… ]}]}
```

Switch on `type` — never on which nullable fields happen to be set. Slides and
cards arrive in the merchant's order; do not re-sort.

**`target_progress` (OpenAPI 3.13.0)** carries `targets` — this customer's progress
against the Target Rules *that block* exposes:

```jsonc
{"type":"target_progress","targets":[
  {"customer_target":"a1b2c3","target_rule":"June Target","title":"June Target",
   "target_period_start":"2026-06-01","target_period_end":"2026-06-25",
   "target_type":"Amount","currency":"INR",
   "target_amount":1000,"achieved_amount":1250,
   "achievement_percentage":125,"remaining_amount":0,
   "status":"Achieved","incentive_type":"Slab Percentage",
   "eligible_incentive":25,"final_incentive":25,"current_slab":"100% - 150%",
   "next_milestone":null,"last_calculated_on":"2026-07-01 02:00:00"}]}
```

**Render it; do not compute it.** Eligibility, achievement, UOM conversion,
remaining value, incentive, current slab, next milestone, status and visibility
are all already decided. There is nothing left to work out on the client.

**`achievement_percentage` is NOT capped at 100.** 125% returns `125`. Cap the
*bar* if you like; do not cap the number.

**`currency` is on every entry, both target types.** It is the company's base
currency, derived and never chosen — achievement is summed from
`Sales Order Item.base_net_amount`, which ERPNext stores in base currency. A
Quantity target is counted in `uom` and still carries a currency, because its
incentive is money: a percentage incentive applies to the achieved *amount*.
Format the reward with this, not with a client-side default.

**Show `final_incentive`, not `eligible_incentive`.** `final_incentive` is the
authoritative post-slab, post-cap reward. The two are identical today and exist
separately so a later settlement workflow can reduce one against the other
without a contract change; a client showing the eligible figure would then
display a reward nobody receives.

**`remaining_amount` / `remaining_quantity` are `max(target - achieved, 0)`** and
never negative. Only the one matching `target_type` is populated; the other is
`null`. `achieved_amount` is present for **both** types, because a percentage
incentive applies to it.

**`next_milestone` is already worked out** — the next slab's achievement % and how
much more is needed. It is `null` when the incentive is not slab-based or the
customer is past the top slab. Never parse a slab table.

**Three different date ranges exist, and `targets` depends on all three being kept
apart.** The Target Period says which sales counted; the Report Window says when
the backend recalculates; and the block's own Show From / Show Until say when this
card appears. **A target whose sales period closed is still shown** while its
display window is open — so do not hide a card because `target_period_end` has
passed, and do not infer visibility at all. If it is in `targets`, show it.

**An empty `targets` is normal**, not an error: the block is configured but
nothing applies to this customer today. No reason is given, by design.

**There is no targets endpoint.** The only way to read target progress is a block,
and the customer comes from the session — no call accepts a customer or a list of
Target Rules.

**Every block carries `section_style`** — one of `default`, `muted`,
`brand_soft`, `accent`, `dark`. It is the semantic band the block sits in, and it
comes from the **placement**, not from the Block: the same Block can be `muted`
on one page and `dark` on a route, so never cache a style against a block name.

The intended shape is a full-width section wrapping the existing fixed-width
container:

```html
<section class="section section-muted">
  <div class="content-container">…the existing block renderer, unchanged…</div>
</section>
```

**The SPA owns what each key looks like** — colour, padding, text colour,
breakpoints, the content width and the full-bleed behaviour are all yours, in
source-controlled CSS. The backend never sends a class name, a colour or any CSS;
it sends one of five approved words. `default` means the ordinary page
background, and it is always present (rows predating the field project as
`default`), so you can switch on it without a null check.

**Every block also carries `content_width`** — `contained` or `full_width`. This
is a second, INDEPENDENT axis: `section_style` paints the full-width band,
`content_width` says whether the block spans that band or stays inside the fixed
container.

```html
<!-- contained -->                    <!-- full_width -->
<section class="section-muted">       <section class="section-default">
  <div class="yob-content-container">   …block renderer…
    …block renderer…                  </section>
  </div>
</section>
```

A hero carousel is typically `default` + `full_width`; a product grid
`brand_soft` + `contained`. **All ten combinations are valid** — do not derive
one key from the other, and do not restrict `full_width` to banners: any block
type may use it, and the merchant may legitimately want a full-width promo or
product grid.

**Horizontal containment only.** It does not control the section background,
vertical spacing, block or image height, which responsive image is chosen, or any
margin/padding — those stay in your CSS. As with `section_style`, it comes from
the **placement**, so the same Block may be `full_width` on the home route and
`contained` on a page; never cache a width against a block name. It is always
present (rows predating the field project as `contained`).



**Slides and cards are typed rows.** A carousel slide (`BannerCarouselSlide`) and
a promo card (`PromoCard`) are the same shape — one media pair, a caption and a
shared destination — and both are fully defined in `openapi.json`, so generate
the DTOs rather than hand-writing them:

```jsonc
{"desktop_image":"/files/s.png","mobile_image":"/files/s-sm.png",
 "title":"Monsoon offer","alt_text":"…","destination":{…}}
```

All five keys are always present; each may be `null` except the destination rule
already described. Images are **relative paths** (`/files/…`), matching the
catalogue convention — do not expect an absolute URL. Fall back to
`desktop_image` when `mobile_image` is null.

**Height fields.** `desktop_height_px` and `mobile_height_px` are returned on
`image_banner`, `banner_carousel` and `promo_grid` **only** — a `product_grid` is
sized by its cards and a `rich_text` by its content, and neither carries them at
all. `null` means the merchant set no height: apply your own default rather than
collapsing the element to zero.

**Product Grid items are ordinary `ListingCard` rows**, produced by the same
catalogue service as `get_items`: simple items are `price_state: "priced"`, and a
variant family is `price_state: "select_options"` with every money field `null` —
no child variant's price is ever borrowed. A grid whose category became unusable
answers `category: null` and `items: []`; it never falls back to other products.

**Caching.** Menus are customer-independent. A page containing a Product Grid is
**customer-priced** — never cache or share that response across users.

### Header product suggestions (Phase 26A)

**`catalog.get_product_suggestions(search)`** — a few public products for the
header typeahead. **Navigation only.**

```jsonc
{"items":[
  {"item_code":"DRILL-001","item_name":"Cordless Drill",
   "slug":"cordless-drill","image":"/files/drill.jpg","is_template":false}]}
```

**Ask only from 3 characters.** Below that the server answers `{"items": []}`
without querying anything — the same floor you apply, enforced rather than
trusted. A short search is **not an error**, so do not render one.

**At most 8 results**, ordered by product name, deterministic for the same query.
There is no pagination, no cursor, no facets and no `limit` parameter — the cap
is server-owned.

**No money, by design.** No rate, discount, tax, UOM, conversion factor, stock,
warehouse or pricing rule, and none will be added. Do not render a price in the
dropdown; the product page is authoritative once clicked. This is not a small
`ListingCard` — it is a separate, deliberately lighter contract.

**Same products as the catalogue.** Eligibility is the listing's own, so anything
suggested is something `get_items` would list: public slug required, disabled and
unpriced products excluded, and a **variant family appears once as the family**
(`is_template: true`) while generated variants never appear on their own. Open a
family with the normal family route — it resolves options, it is not directly
buyable.

**Matching** is the catalogue's, shared with `get_items`: each word matches the
product **name or its item code**, AND across words, with `%` and `_` treated as
literal characters. `hex 10` can take `hex` from the name and `10` from the code,
and a code fragment such as `STO-ITEM-2026` finds products directly. Description,
category, Item Group and Brand are not searchable, and there is no fuzzy matching.

**Global scope.** Not filtered by the category being browsed — the same products
answer from the cart, account, orders or a product page. Authenticated like every
other catalogue call; the customer comes from the session, so a buyer is never
shown a product their own catalogue would not list.

`image` is the stored relative path or `null`, the same convention `ListingCard`
uses — your existing media helper works unchanged. Over 100 characters or more
than 6 words answers `search_too_long`, exactly as `get_items` does.

### System route content (Phase 25G)

The same reusable Content Blocks can also appear at fixed positions inside
**existing application pages** — above the cart, below a product — without those
pages knowing what a block is.

**`cms.get_route_content(route_key)`** returns every slot of one route at once:

```jsonc
{"route_key":"cart","slots":[
  {"key":"above_cart","blocks":[ {"type":"rich_text", …} ]},
  {"key":"below_cart","blocks":[]}]}
```

**One request per ROUTE, never per slot.** Ask once when the page loads and hand
each slot to its own `<yob-content-slot>`.

**`blocks` is the identical `ContentBlock` union `cms.get_page` returns** —
same projector, same five types, same fields. A renderer written for
`/pages/:slug` works here with no changes, and it must not learn which mechanism
placed a block.

**Every declared slot is returned, empty ones included.** An empty `blocks` is
normal, not an error; render nothing. The stable shape means you never have to
test whether a key exists.

**Angular owns where slots are; the merchant owns what is in them.** A merchant
cannot create a route or invent a position — they choose among the positions the
application already renders, and order the blocks inside one. Adding a slot is a
code change in both repositories.

| `route_key` | Slots, in render order |
|---|---|
| `home` | `hero`, `main`, `bottom` |
| `catalog` | `above_listing`, `below_listing` |
| `category` | `above_listing`, `below_listing` |
| `product` | `above_product`, `below_product` |
| `cart` | `above_cart`, `below_cart` |
| `account` | `above_content`, `below_content` |
| `orders` | `above_list`, `below_list` |
| `order_detail` | `above_order`, `below_order` |

`openapi.json` carries the same table as `x-route-slots`, so slot constants can
be generated rather than transcribed.

**Login, checkout, payment and the payment callback have no slots** and answer
`content_route_unknown`. That is a deliberate exclusion — no merchant content
around a credential form or between cart and payment.

**Caching.** A slot may hold a Product Grid, which is priced for the buyer
looking at it, so this response is **customer-specific** — never cache or share
it across users. At most three Product Grids exist across a whole route, enforced
when the merchant saves, so the response stays bounded.

### Product merchandising: gallery and content (Phase 27B)

`catalog.get_item` now also returns **`gallery`** and **`sections`**, on **both**
branches — a simple product and a variant family. A product page is still **one
request**; there is no separate gallery or content call.

```jsonc
{"gallery":[
   {"image":"/files/front.jpg","alt_text":"Front view","caption":null,"is_primary":true},
   {"image":"/files/side.jpg","alt_text":"Side view","caption":"Side profile","is_primary":false}],
 "sections":[
   {"title":"Specifications","blocks":[
     {"type":"key_value","items":[{"key":"Voltage","value":"18 V"}]},
     {"type":"table","columns":["Model","Torque"],"rows":[["DR-100","40 Nm"]]}]}]}
```

**Both keys are always present and always arrays.** An unmerchandised product
answers `[]` — never null, never a missing key — so no existence checks.

**Array order is the merchant's order.** No `sort_order` is published for
galleries, sections or blocks; render them as they arrive and never re-sort.

**Gallery.** `is_primary` marks which image opens **first**; it does **not** move
that image in the thumbnail strip. Zero primaries is normal — fall back to the
first element. `image` stays the legacy Item image and is **never** synthesised
into a gallery row, so an empty `gallery` genuinely means none was configured and
you may fall back to `image`.

**Sections.** A published section always has at least one block — empty ones are
omitted rather than shipped as bare headings, so you need no "is it empty" guard.
Disabled sections never appear. These are **vertical sections, not tabs**: no tab
key, accordion mode or layout metadata exists.

**The six block types** — `rich_text` · `key_value` · `table` · `image` ·
`download` · `video` — discriminated on `type`.

> **This is NOT the Phase 25 `ContentBlock`.** That union serves CMS pages and
> route slots and carries `section_style`/`content_width`. This one is product
> merchandising and carries no presentation metadata. `rich_text` and `image`
> exist in both as **different shapes** — do not share a type or a renderer
> assumption.

**Tables.** Every row has exactly `columns.length` cells, padded with `""`, so no
width check is needed. A merchant who narrows a table keeps the wider data in the
database but you only ever receive the current width.

**Ownership, and the two schemas that express it.** Merchandising belongs to the
public product: a simple Item's own, or the **template's** for a whole family.

| Call | Schema | Merchandising |
|---|---|---|
| `get_item` (simple) | `ProductPageDetail` = `ProductDetail` + `ProductMerchandising` | **yes**, required |
| `get_item` (family) | `VariantFamily` + `ProductMerchandising` | **yes**, required |
| `resolve_variant` | `ProductDetail` | **no** — and a generated client must not expect it |

A **product page** and a **resolved SKU** are deliberately different shapes.
Selecting a size changes the SKU, price, UOM and stock; it must **not** reload or
replace the gallery or the content, which is why `resolve_variant` returns the
base detail without them.

> Corrected in **3.9.1**. In 3.9.0 `ProductDetail` carried `gallery`/`sections`
> as required *and* was the schema `resolve_variant` returns, so a strict client
> generated from that document expected merchandising a variant selection never
> sends. The runtime was always correct; only the modelling was wrong.

**Safety.** `rich_text` is sanitised on save *and* on read; still render it
through your own trusted-HTML policy. `video` is an http(s) **URL only** — never
iframe or embed markup; you decide how to present it. `download.file` is the
stored Frappe file URL, never a filesystem path.

### Variant families

A product URL addresses a **simple Item** or a **variant family (Item Template)** —
never an individual variant. Variants have no public slug; a buyer reaches one by
choosing attributes on the family page and the **server** resolves the SKU.

`catalog.get_item` answers one of two shapes, told apart by `is_template`:

```jsonc
// is_template: 1  — a family. NO price fields at all.
{
  "name": "TSHIRT", "item_name": "...", "custom_slug": "tshirt", "image": null,
  "is_template": 1, "is_purchasable": 0, "variant_of": null,
  "attributes": [                       // template order; render in this order
    {"attribute": "Colour", "numeric": 0, "values": ["Red", "Blue"]},
    {"attribute": "Size",   "numeric": 0, "values": ["Medium", "Large"]}
  ],
  "variants": [                         // ACTUAL combinations, nothing else
    {"item_code": "TSHIRT-RED-M", "attributes": {"Colour": "Red", "Size": "Medium"}},
    {"item_code": "TSHIRT-BLU-L", "attributes": {"Colour": "Blue", "Size": "Large"}}
  ]
}
```

**`variants[]` is the truth about what can be bought.** `attributes[].values` exists
to render controls; it is **not** a grid. Red/M and Blue/L existing does **not** make
Red/L real — show any pair missing from `variants[]` as **disabled**, never as a
choice. `values` are already in the merchant's own order (S, M, L), so do not sort
them. Never build an item code from attribute values: SKU naming is ERPNext's.

**`catalog.resolve_variant(template, attributes, qty)`** turns a completed selection
into the actual variant and returns **the same payload as a simple product page**
(plus `variant_of` and `selected`), so one renderer serves both.

```
GET /api/method/yob_storefront.api.catalog.resolve_variant
      ?template=TEE
      &attributes=%7B%22Colour%22%3A%22Orange%22%2C%22Size%22%3A%22Medium%22%7D
      &qty=1
```

`template` is the family's `data.name`. `attributes` is a **JSON object,
URL-encoded into the query string**, holding **every** attribute the family
defines — a subset answers `variant_attributes_required`. `qty` defaults to `1`
and simply reprices the preview; it is not a cart operation. `selected` in the
response is read from the variant's stored rows, so it is safe to trust over what
you sent. Nothing is stored server-side: re-anchoring, clearing and re-choosing
attributes needs no session state, and only a complete selection is ever resolved.

| Answer | Meaning |
|---|---|
| `data` | resolved: use `data.name` as the `item_code` for `add_to_cart` |
| `variant_attributes_required` (422) | not every attribute chosen yet |
| `variant_not_available` (422) | that combination has no salable variant |
| `variant_family_unsupported` (422, from `get_item`) | Manufacturer-based family; not configurable online |

`add_to_cart` still takes **`item_code` + `qty` only**. A family's own code is refused
with `item_is_template` (422) — a family is never buyable.

**Listing.** `catalog.get_items` returns one card per simple Item and **one card per
family**, never one per variant. Every card carries `has_variants` and `price_state`:

| `price_state` | Meaning | Render |
|---|---|---|
| `priced` | a simple Item; all money fields populated | price as today |
| `select_options` | a family; **all money fields are `null`** | "Select options" — never invent a price |

ERPNext cannot price a template, and quoting one variant's rate would show a number
no buyer is charged, so a family card deliberately carries no money.

**MRP and quantity guidance (OpenAPI 3.12.0).** `catalog.get_item` (simple) and
`catalog.resolve_variant` both carry two more resolved-SKU facts, taken from the
**same Item Price row the rate came from**. Selecting another variant re-resolves
them with the price, so no extra fetch is needed.

```jsonc
{"mrp": 1000,
 "quantity_control": {"moq": 10, "quantity_multiplier": 6, "allowed": true}}
```

**`mrp` is display only.** It is not a base price, rate, discount or total,
nothing else in the payload is derived from it, and the backend computes **no
saving and no percentage** against it — if you want "You save ₹300", that is a
frontend decision, not a value the API supplies. It is not validated against the
selling rate, so it can legitimately be lower. `null` when not configured.

**`quantity_control` is guidance, never enforcement.** The backend applies none
of it: cart, checkout and Sales Order accept exactly the quantities they accepted
before. Nothing returns a "below MOQ" or "bad step" error, and none exists.

* `moq` — the quantity the input **starts** at.
* `quantity_multiplier` — the **step from that start**. `moq: 10`,
  `quantity_multiplier: 6` offers **10, 16, 22, 28** — *not* 12, 18, 24, and
  *not* "must be divisible by 6".
* only `moq` set → start there, step by your existing default.
* only `quantity_multiplier` set → start at your existing default, step by it.
* **apply either value only when `allowed` is `true`.**

**`allowed: false` does not mean the product cannot be bought.** It means the
authoritative pricing preview applied a Pricing Rule — a rate or discount rule, a
promotional scheme, a Product Discount or a free-item rule — whose behaviour may
change at a quantity threshold, so stepping is no longer a promise the backend
can keep. Fall back to your ordinary quantity input and let the buyer type any
quantity. Do **not** try to reverse-engineer the rule.

`moq` and `quantity_multiplier` are a **pair** under that one flag. There is
deliberately no per-field state. Both stay populated when `allowed` is `false`,
for transparency — they must simply not be applied.

**`mrp` is independent of `allowed`.** It has no quantity behaviour and therefore
no conflict: display it whenever it is non-null, including alongside
`allowed: false`.

Zero and negative are normalised to `null` server-side for all three, so `null`
is the only "not configured" value you need to handle.

**Not on listing cards.** `get_items`, `ProductSuggestion` and
`get_browse_categories` are unchanged — these are product-detail buying-area
facts and the catalogue payload stays light.

**Stock fields on `catalog.get_item`** — `is_stock_item`, `warehouse`,
`actual_qty`. `actual_qty` is in **`stock_uom`, never converted to the selling
unit** — price per Strip and availability in Nos are two different facts. It is
**three-valued and must be rendered as such**:

| Value | Meaning | Render as |
|---|---|---|
| `null` | quantity does not apply (`is_stock_item = 0`) or no warehouse resolved | nothing / "availability not tracked" |
| `0` | a real answer: none in stock | "out of stock" |
| `n` | quantity in the warehouse this order would draw on | the number |

**`null` must never be shown as "out of stock".** `warehouse` is returned for
transparency only; it is server-resolved per transaction and the buyer cannot
choose or send one.

**Browsing the whole catalogue (OpenAPI 3.10.0).** `scope_value` is **optional**.
Omit it and `catalog.get_items` lists every eligible public product instead of one
category — the `/products` scope. Nothing else changes: same card shape, same
eligibility, same sort, same cursor, same `pagination` block. `query.scope_value`
comes back `null`, which is the honest echo of "no category".

```
GET …catalog.get_items                       -> the whole catalogue
GET …catalog.get_items?scope_value=power-tools  -> that category only
```

Two rules to code against:

* **Filters need a category.** Which facets exist is a property of a category, so
  sending `storefront_filters` without `scope_value` answers
  `storefront_filter_context_required` — it is not silently ignored. Hide the
  facet UI when no category is selected.
* **The scope is part of the cursor.** Re-fetch from page one when the buyer
  moves between the catalogue and a category; a crossed cursor answers
  `cursor_invalid`.

`scope_type` is unchanged — `all` and `collection` are still reserved and still
answer `unsupported_scope`. Catalogue-wide browsing is the ABSENCE of
`scope_value`, not a scope type.

**`page_size` maximum is now 24** (OpenAPI 3.10.0; it was 48). Default is also 24,
and out-of-range is still **refused, not clamped**. Ask for more products with the
cursor, not with a bigger page.

**`catalog.get_browse_categories()`** returns every enabled, **listable** category,
**flat, at every depth** — the chip row for `/products`:

```jsonc
{"categories":[
  {"name":"Drills","category_name":"Drills","slug":"drills",
   "parent_category":"Power Tools","display_order":1,"level":1},
  {"name":"Sanders","category_name":"Sanders","slug":"sanders",
   "parent_category":"Power Tools","display_order":2,"level":1}]}
```

Use it instead of walking `get_categories` one level at a time. Metadata only — no
items, prices or stock. Ordered by `level`, then `display_order`, then label.

**Every row is a valid `get_items?scope_value=` target.** You can render any of
them as a chip without checking anything first: none of them will answer
`category_not_listable`. Three kinds of category are withheld — disabled, no
slug, and **group categories** (`is_group = 1`), which hold sub-categories rather
than products.

There is no `is_group` field, because every row is listable by construction.

**Excluding groups does not flatten the tree to one level.** A listable category
at depth 1, 2 or 3 is still returned whatever its ancestors are; only the
non-listable nodes drop out. And no aggregation is implied — a group is never
returned as a chip that lists its subtree, because `get_items` scopes to exactly
one category with no descendant recursion.

**`parent_category` may name a category that is not in this list** — a listable
child of a group keeps its real parent, which is a grouping key rather than a
chip reference. `level` likewise counts the full taxonomy, groups and disabled
ancestors included.

**There is no `All` category.** The "All" chip is your own UI state, and selecting
it means calling `get_items` with no `scope_value`. A disabled category never
appears; an enabled child of a disabled parent still does, and its `level` still
counts that parent.

**Category object:** `name`, `category_name`, `slug`, `parent_category`,
`display_order`, `thumbnail`, `banner`, `meta_title`, `meta_description`.
`get_categories` also returns `meta.count`.

**`cms.get_config`** returns `store_name`, `default_currency`,
`default_price_list`, `company`, `store_domain`, `store_logo`,
`store_favicon`, `footer_copyright`, `footer_menu`, `allow_guest_purchase`,
`default_warehouse`, `allowed_payment_modes`.

> **`store_favicon`** (3.19.0) is a site-relative URL to a verified public file,
> or `null`. Same publication rule as `store_logo`. Keep your bundled fallback
> for `null`.

> **`default_terms_page` and `default_privacy_page` were REMOVED in 3.18.0.**
> They linked Frappe `Web Page` records, were published here, and were consumed
> by nothing. Merchant legal and informational pages are `YOB Storefront Page`
> documents, reached through the footer menu (`footer_menu`) and the public
> `/pages/:slug` route.

> **`default_warehouse` is inert — do not use it.** The backend resolves the
> warehouse for every transaction through ERPNext itself, and no pricing, cart,
> order or stock-availability path reads this field. There is no buyer-facing
> warehouse concept: no endpoint accepts a warehouse, and the Cart stores none.
> It is returned for compatibility only.

> **Known quirk — `allowed_payment_modes` is always `[]`.** The backend reads a
> field named `allowed_payment_modes` while the DocType field is
> `allowed_payment_methods`. Documented as current truth. **Do not use it** to
> decide payment methods — use the payment-method endpoints, which are
> authoritative.

Listing and detail responses use their own field sets. They are **not**
normalised to a single shape; build separate DTOs rather than assuming a
category card and a category detail carry identical fields.

---

## 3. Cart — all authenticated

> This section documents **current** behaviour. A future redesign is described
> at the end under *DEFERRED* — do not implement that now.

### Response-shape asymmetry — read this carefully

| Endpoint | Returns |
|---|---|
| `cart.get_cart` | **envelope object**: `{ cart, contact, billing_address, shipping_address, cart_updated, removed_items, price_updated_items }` |
| `cart.add_to_cart` | **flat Cart document** (the same fields as the inner `cart` object above) |
| `cart.remove_from_cart` | **flat Cart document** |
| `cart.set_cart_*` | **small acknowledgement object** — see §5 |

These three shapes are genuinely different. Parse them separately, and treat
`get_cart` as the canonical read.

### `GET cart.get_cart`

`data.cart` fields: `name`, `customer`, `company`, `company_address`, `user`,
`order_type`, `currency`, `selling_price_list`, `contact_person`,
`billing_address`, `shipping_address`, `is_shippable`, `total_quantity`,
`net_total`, `tax_total`, `total_discount`, `coupon_code`, `coupon_discount`,
`grand_total`, `status`, `sales_order`, `ordered_on`, `checkout_by`, `items[]`.

`items[]` fields: `item_code`, `item_name`, `item_slug`, `image`, `quantity`,
`uom`, `stock_uom`, `conversion_factor`, `base_price`, `rate`, `amount`,
`discount_percentage`, `discount_amount`, `line_discount`, `tax_amount`,
`total_amount`, `pricing_rules`, `pricing_rule_apply_on`, `pricing_rule_label`,
`item_expiry_date`, plus Frappe's `parent`/`parentfield`/`parenttype`.

**`quantity` is counted in the row's own `uom`, and `rate` is per that unit.**
The unit is the one ERPNext resolved when the line was first priced and it is then
held steady for that line, so a merchant who later changes the item's selling UOM
cannot change what an already-chosen quantity means. Render `quantity` with `uom`
("2 Box"); `pricing_rows[]` carries `uom`, `conversion_factor` and ERPNext's
`stock_qty` for the same line. A line added before a merchant's UOM change can
therefore show a different unit from today's product page — that is deliberate,
not drift.

`data.contact`, `data.billing_address`, `data.shipping_address` are **resolved
objects** (display strings, city, state, country, pincode) — not just ids.

**Reconciliation fields** — `cart_updated` (boolean), `removed_items[]`,
`price_updated_items[]`, `uom_changed_items[]`. `uom_changed_items[]` lists item
codes whose **unit meaning** moved — the merchant edited the item's conversion
factor, or removed the UOM the line was priced in — so "2" is now worth something
different. Empty in normal operation; when it is not, tell the user explicitly. The server silently removes items that became
unavailable and re-prices the rest on every read. If `cart_updated` is true,
tell the user what changed.

### `POST cart.add_to_cart`

**Takes `item_code` and `qty`. Nothing else** — no unit, no conversion factor, no
warehouse, no price. `qty` is a **delta** added to any existing line for that SKU,
counted in that line's `uom`.

**`cart_item_uom_changed` (409).** If the merchant changed the item's selling unit
after the line was priced, the quantity you are sending (in today's unit) and the
quantity on the line (in its own) do not mean the same thing, so the add is
refused and **nothing changes**. `details` gives `item_code`, `existing_uom` and
`current_uom`: tell the buyer the unit changed, and offer to remove the line so it
can be added again — the new line picks up the current unit by itself. Never
convert the quantity client-side, and do not retry the same call.

```json
{ "item_code": "ITEM-001", "qty": 2 }
```

> ### ⚠️ `qty` is a DELTA, not the new quantity
>
> ```
> line has qty 2  →  add_to_cart(item, qty=5)  →  line becomes 7   (one row)
> ```
>
> The supplied `qty` is **added** to any existing line for that `item_code`. It
> does **not** replace it, and it does **not** create a second row.
>
> **A quantity stepper must send the difference.** Moving 2 → 5 means sending
> `qty=3`. Sending `qty=5` gives you 7.
>
> **This call is NOT idempotent.** A retry, double-submit or double-click
> **adds twice**. Disable the control while in flight, and never auto-retry
> this call on a network error — the first attempt may already have applied.
>
> There is **no absolute set-quantity endpoint**. To set a value outright,
> either compute the delta client-side, or `remove_from_cart` then
> `add_to_cart` with the target quantity.

Other rules:

- **One row per `item_code`.** The backend keeps a single row deliberately:
  ERPNext evaluates a Pricing Rule's `min_qty`/`max_qty` against the **row**
  quantity, so two rows of 5 would miss a `min_qty=10` rule that one row of 10
  satisfies.
- **Fractional quantities are accepted** (e.g. `2.5`).
- `qty` must be **> 0** — `0` or negative answers 422 `quantity_invalid`
  with `field: "qty"`.

### `POST cart.remove_from_cart`

```json
{ "item_code": "ITEM-001" }
```

Removes the **whole line**, regardless of quantity. There is no partial
decrement endpoint.

### `POST cart.clear_cart` / `apply_coupon` / `remove_coupon`

`apply_coupon` takes `{ "code": "…" }`. Coupon errors are a family of their own
— see `ERROR-CODES.md`.

### Pricing and currency

**All money is server-authoritative.** `rate`, `amount`, `discount_*`,
`tax_amount`, `net_total`, `tax_total`, `grand_total` and `currency` are
calculated by ERPNext's pricing engine on the server. The frontend displays
them and never recomputes them. `cart.currency` is the authority for
formatting — do not use a locale default.

### Cart expiry

Expiry is **whole-cart**, driven by `YOB Store Settings.cart_expiry` (hours)
against the cart's `modified` timestamp. When it lapses, the server clears
**all** items and totals on the next read. There is no per-line expiry today;
`item_expiry_date` exists on the row but is not the mechanism.

### DEFERRED / NOT CURRENT CONTRACT

The backend project state also describes a **future** Cart redesign. **None of
it is implemented. Do not build against it:**

- independent duplicate rows for the same item;
- stable per-line identity;
- immutable line quantity;
- per-line expiry.

Current behaviour is: **one row per `item_code`, `qty` added as a delta**, whole-line
removal, and whole-cart expiry — as documented above. ("Upsert" is deliberately
avoided as a description here: it is ambiguous about whether the supplied
quantity replaces or accumulates. It accumulates.)

---

## 4. Addresses & Contacts — all authenticated

| Endpoint | Method | Params |
|---|---|---|
| `address.get_addresses` | GET | — |
| `address.get_contacts` | GET | — |
| `address.add_address` | POST | body fields (see below) |
| `address.add_contact` | POST | body fields |
| `address.update_address` / `update_contact` | POST | body fields |
| `address.delete_address` / `delete_contact` | POST | `name` |

**Address object:** `name` ← **the identifier you send back to setters**,
`address_title`, `address_type`, `address_line1`, `address_line2`, `city`,
`state`, `country`, `pincode`, `display` (pre-rendered HTML block),
`is_primary_address`, `is_shipping_address`.

**Contact object:** `name` ← identifier, `first_name`, `last_name`, `full_name`,
`email`, `phone`, `salutation`, `designation`, `gender`, `company_name`.

Notes:

- `name` is a **Frappe document name**, e.g. `"Example Contact-Example Buyer Ltd"` — it
  contains spaces and hyphens. Treat it as an opaque string; never parse it.
- `display` is server-rendered HTML with `<br>`. Render as HTML or strip tags —
  do not assume plain text.
- The Customer link is attached **server-side** from the session. A caller
  cannot attach an address or contact to another Customer.
- **Billing and shipping share one Address list.** There is no separate
  shipping address book — `address_type` is informational, and either address
  may be selected for either role.
- India-specific fields (GSTIN, state code) appear inside `display` when
  present; they are not separate response fields.
- **Create responses are minimal.** After `add_address` / `add_contact`, re-read
  the list rather than assuming the response contains a fully resolved object.

There are no other address/contact endpoints in the storefront contract.

### 4.1 `update_address` / `update_contact` are PARTIAL updates

**Send the fields your form edits. Nothing else.** Both endpoints key on whether
a field was **present in the request**, not on whether its value is truthy:

| You send | Result |
|---|---|
| field omitted | **unchanged** — the stored value is preserved |
| field with a value | validated and applied |
| field with an explicit empty value (`""`) | **cleared**, where the field is optional |
| field with an invalid value | `validation_failed`, and the record is untouched |

```jsonc
// The address has address_line2, phone, email_id and both default flags set.
{ "name": "Example Billing-Billing", "address_line1": "2 New Road" }
// -> address_line1 changes. Everything else is exactly as it was.
```

**Do not resend untouched optional fields to protect them.** That was a real
workaround for a real bug — `update_address` used to assign every field
unconditionally, so an omitted field was written as blank and silently
destroyed. It no longer behaves that way, and padding the payload now risks the
opposite mistake: sending `""` for a field the user never touched will **clear**
it, because an explicit empty value is a deliberate instruction.

`name` is required and identifies the record. It is **not** editable — changing
`address_title` renames nothing, so document names and every link pointing at
them stay stable.

Both are **idempotent**: sending the same payload twice converges on the same
record.

Errors: `validation_failed` (422, with `field` where the failing field can be
identified), `address_not_found` / `contact_not_found` (404).

### 4.2 Deleting may legitimately be refused

`delete_address` / `delete_contact` take `name` and return an empty `data` on
success. Deletion is **conditional**: Frappe refuses to delete a record another
document still points at.

| Outcome | Status | Code |
|---|---|---|
| deleted | 200 | — |
| unknown, or not yours | 404 | `address_not_found` / `contact_not_found` |
| still referenced | **409** | **`address_in_use` / `contact_in_use`** |

An address or contact is "in use" when a **Cart** has it selected, a
**historical Sales Order** references it, or it is the **Customer's default**.

**Nothing is detached automatically.** The backend will not clear a Cart's
selection or rewrite an order so a delete can proceed — that would either break
a live checkout or alter history. The customer must change the selection
themselves first.

The 409 carries **only the code and a plain sentence**. It deliberately does not
name the referring documents: identifying which order or cart blocks the delete
is internal information, and Frappe's own message for this case embeds an
absolute Desk URL. Show your own message from the code; there is nothing to
parse.

> **404 and 409 mean different things.** 404 is terminal — remove the row.
> 409 means the record still exists and is still valid; leave it in the list.

### 4.3 After a mutation: re-read, never auto-retry

**Re-read the list after every successful mutation.** The server invalidates its
own list cache on write, so a `get_addresses` / `get_contacts` immediately after
a write returns the new state — you do not need to wait, poll, or bust a cache.

**Do not automatically retry a delete whose response you did not receive.**
Update is safe to repeat; delete is not, and the danger is not a double
deletion:

```
delete succeeds -> response lost -> client retries -> 404 not_found
```

That 404 is indistinguishable from "this never existed", so an automatic retry
turns a **success** into what looks like an error. On an uncertain delete,
**re-read the list** and see whether the record is gone. The same applies to any
generic mutation-retry layer: there is no server-side request-deduplication for
these endpoints, so do not add a blanket client-side retry either.

---

## 5. Checkout cart selections — authenticated

| Endpoint | Body | Returns |
|---|---|---|
| `cart.set_cart_contact` | `{ "contact_person": "<Contact.name>" }` | `{ "contact_person": "…" }` |
| `cart.set_cart_billing_address` | `{ "billing_address": "<Address.name>" }` | `{ "billing_address": "…", "shipping_address": "…" }` |
| `cart.set_cart_shipping_address` | `{ "shipping_address": "<Address.name>" }` | `{ "shipping_address": "…" }` |

### The rule that matters

**A setter returns an acknowledgement, NOT the Cart.**

```
setter  →  { "contact_person": "…" }   ← selection echo only
        →  frontend MUST call get_cart
        →  ingest the canonical Cart
```

Totals, `is_shippable`, taxes and reconciliation flags are **not** in the setter
response. Treating the setter response as a Cart will leave your UI stale.

### Billing auto-fills shipping

`set_cart_billing_address` returns **both** `billing_address` and
`shipping_address`. When shipping is unset, setting billing also populates
shipping. That is why the response carries both — reflect both in your state,
then refresh with `get_cart`.

### `is_shippable` is server-owned

Derived on every reprice from whether any line is a stock item. It can **change
on any Cart response** — adding a digital-only item can turn it off, adding a
physical item turns it on. Re-read it from each Cart response; never cache it
across a mutation, and never compute it client-side.

Setting a shipping address on a non-shippable cart answers
`shipping_not_applicable`. Ownership violations answer `contact_invalid`,
`billing_address_invalid`, or `shipping_address_invalid`.

---

## 6. `POST checkout.proceed_to_payment` — authenticated

**No request body.** Requires `sid` + `X-Frappe-CSRF-Token`. Everything is
derived from the session and the buyer's open cart.

```json
{ "message": { "data": {
    "payment_request": "ACC-PRQ-2026-00002",
    "payment_url": "/payment/<token>",
    "token": "<token>"
}, "notice": "Proceed to payment" } }
```

### Status semantics — handle **both** as success

| Status | Meaning |
|---|---|
| **201** | a Payment Request was **created** (first checkout, or a replacement because the cart changed) |
| **200** | an existing open obligation was **reused** — same request, same token |

An unchanged cart reuses the same obligation and token. If the cart changed, the
server issues a replacement and **immediately revokes the old token**.

`payment_url` is a **relative SPA path** — your app must own the `/payment/:token`
route. The token expires **1 hour** after issue.

Precondition failures (422 unless noted): `cart_not_found` (404), `cart_empty`,
`contact_required`, `billing_address_required`, `shipping_address_required`
(only when the cart is shippable).

**This is the authenticated hand-off.** Everything after it is public.

---

## 7. Public payment — `/payment/<token>`

> ### `/payment/<token>` IS PUBLIC
>
> **A storefront session is NOT required.** The token is the credential for one
> exact Payment Request. A payer may arrive from a Checkout redirect, a shared
> link, an email, or an incognito window with no `sid` at all.
>
> **Do not put this route behind your session guard.**

### `GET payment.get_checkout_data` — **PUBLIC**

Query: `token`.

Serves **two source shapes**. Branch on `data.source_doctype`:

**`"Cart"`** (before payment initiation) — the full cart envelope
(`cart`, `contact`, `billing_address`, `shipping_address`, `cart_updated`,
`removed_items`, `price_updated_items`) **plus** `source_doctype`,
`source_name`, `payment_request`, `amount`, `currency`, `payment_methods[]`.

**`"Sales Order"`** (after payment initiation committed the order) —
`source_doctype`, `source_name`, `customer`, `company`, `amount`, `currency`,
`items[]`, `billing_address`, `shipping_address`, `contact_person`,
`order_status`, `docstatus`, `payment_request`, `payment_methods[]`.

**Two traps in the Sales Order shape:**
1. `billing_address` / `shipping_address` are **name strings**, not objects.
2. `items[]` is **flat** (`item_code`, `item_name`, `quantity`, `uom`, `rate`,
   `amount`) — not nested under `cart`.

After the source becomes Sales Order, **the Cart is no longer payment truth**.
It is not read, compared or revalidated, and a later cart edit cannot invalidate
the committed payment.

`amount` here is the **normal business amount** (e.g. `135.0`), always taken
from the immutable Payment Request.

Errors: `checkout_token_invalid` (404 — blank, unknown, or revoked),
`checkout_token_expired` (422), `payment_request_stale` (409 — the cart moved
since the obligation was issued; send the buyer back to the cart).

### `POST payment.process_payment` — **PUBLIC**

```json
{ "token": "<token>", "payment_method": "Razorpay" }
```

**These are the only two fields the backend accepts.**

`payment_method` is the Payment Method record **`name`** (the `name` field from
`payment_methods[]`) — **not** `method_code`. Sending `method_code` answers
`payment_method_unsupported`.

**The frontend must NOT send** `customer`, `cart`, `sales_order`, `amount`,
`currency`, `billing_address`, `shipping_address` or `contact` — all of these
come from token-bound trusted server state, and the endpoint has no parameters
for them.

**Pay Later** → `201`:

```json
{ "payment_method": "paylater", "sales_order": "SAL-ORD-…",
  "payment_request": "ACC-PRQ-…", "amount": 135.0,
  "currency": "INR", "payment_status": "Unpaid" }
```

**Razorpay** → `201`:

```json
{ "payment_method": "razorpay", "razorpay_key": "rzp_test_…",
  "order_id": "order_…", "amount": 13500, "currency": "INR",
  "sales_order": "SAL-ORD-…", "payment_request": "ACC-PRQ-…" }
```

> **`amount` here is in PROVIDER MINOR UNITS — paise.** `13500` = ₹135.00.
> Everywhere else `amount` is the business amount. This value is meant to be
> handed to Razorpay Checkout **unchanged**. Do not multiply or divide it.

The response shape is identical whether the provider order was newly created,
reused, or recovered.

### `POST payment.verify_payment` — **PUBLIC**

```json
{ "razorpay_order_id": "order_…",
  "razorpay_payment_id": "pay_…",
  "razorpay_signature": "…" }
```

**No token.** The obligation is resolved through the provider order id. All
three fields are required; a missing one answers `validation_failed` with
`field` naming it.

Success → `200`:

```json
{ "sales_order": "SAL-ORD-…", "payment_request": "ACC-PRQ-…", "payment_id": "pay_…" }
```

**Idempotent.** Re-verifying the *same* payment returns the same body with
notice `"Payment already processed."`. A *different* payment against a settled
obligation answers `payment_already_processed` (409).

### `GET payment_method.get_payment_methods` — authenticated

Query: `customer`, `company`, `order_amount`.

> **`company` is required in practice.** Payment Method Assignments are usually
> Company-scoped, and omitting `company` yields an **empty list**. Pass the
> `company` from the cart or `cms.get_config`.

`customer` is accepted for backward compatibility only — it is overwritten with
the authenticated Customer and a mismatch is rejected.

Each method: `name` ← **use this as `payment_method`**, `method_code`,
`payment_type` (`Online`/`Offline`), `display_order`, `icon`, `description`.
Ordered by `display_order`. Render exactly this list.

For the public payment page use `payment_methods[]` from `get_checkout_data`
instead — same shape, no session needed.

---

## 8. Orders — all authenticated

| Endpoint | Method | Params |
|---|---|---|
| `order.get_orders` | GET | **none** |
| `order.get_order_details` | GET | `order_id` (**required**) |

Both are scoped to the authenticated Customer server-side. A non-existent order
and someone else's order answer **identically** (`order_not_found`, 404), so the
response cannot be used to probe for other customers' orders.

### `GET order.get_orders`

**Takes no parameters.** There is no filter, search, date range, page or limit —
sending any of them changes nothing. The whole list is returned every time.

Array of rows plus `meta.count`. A row has **exactly** these six fields:

```json
{ "name": "SAL-ORD-2026-00001", "status": "Draft", "grand_total": 1350.0,
  "currency": "INR", "transaction_date": "2026-08-13", "delivery_date": "2026-08-13" }
```

**Ordering: `creation` descending — newest order first.** The server sorts;
do not re-sort client-side.

> The sort key is the record's **creation timestamp**, not `transaction_date`.
> These differ: several orders placed on the same day share one
> `transaction_date` but still come back newest-first. Sorting the array by
> `transaction_date` in the client would scramble that order, and `creation`
> is **not** in the response, so the server order is the only way to know it.

> **`currency` is per row.** Each order carries its own stored currency. Never
> format an order-list amount using a store default or environment config — an
> order placed in another currency would render as the wrong money.

### `GET order.get_order_details`

`order_id` is **required**. Omitting it answers **422 `validation_failed`** with
`field: "order_id"` — it is not treated as "list all".

The response object has **exactly these 26 keys**:

| Group | Fields |
|---|---|
| Identity | `name`, `customer`, `status` |
| Dates | `transaction_date`, `delivery_date` (`"YYYY-MM-DD"`) |
| Money | `currency`, `original_total`, `discount`, `subtotal`, `net_total`, `tax`, `grand_total`, `rounded_total` |
| Contact | `contact_person`, `contact_email`, `contact_mobile` |
| Address | `billing_address_name`, `shipping_address_name`, `billing_address_display`, `shipping_address_display` |
| Terms | `payment_terms_template`, `tc_name`, `terms` |
| Collections | `items[]`, `taxes[]`, `payment_logs[]` |

Every scalar above may be `null` except `name`, `customer`, `status` and
`currency`. The three collections are always arrays, possibly empty.

`items[]` rows:

```
item_code  item_name  description  image  qty  uom
price_list_rate  rate  discount_percentage  discount_amount  amount  net_amount
```

`payment_logs[]` rows (Razorpay Payment Log, newest first; empty for an unpaid
or Pay Later order):

```
name  payment_status  payment_method  payment_amount  currency
razorpay_order_id  razorpay_payment_id  email  contact  creation
```

> `payment_method` here is the **provider's** method string (`"netbanking"`,
> `"card"`, …) — Razorpay's value for how the payer actually paid. It is not
> the YOB Payment Method `name` you send to `process_payment`.

> **`taxes[]` is passed through raw** from ERPNext's `Sales Taxes and Charges`
> child table, not projected into a YOB shape. Its columns are ERPNext's and are
> **not pinned by this contract** — treat them as display-only and do not build
> required DTO fields on them. Every real order observed on the backend so far
> has `taxes: []`, so no row shape has been verified against live data.

#### Contact fields come from the order, not the Contact master

`contact_person` / `contact_email` / `contact_mobile` are read from the Sales
Order's own stored fields, so editing a Contact does not rewrite past orders —
the same guarantee the addresses have below.

They are, however, **frequently `null`** on orders placed through storefront
checkout: only `contact_person` is populated at commitment today. Render them
defensively and do not require them.

#### Addresses — historical snapshot, stable types

```json
{
  "billing_address_name":     "Example Billing-Billing",
  "shipping_address_name":    "Example Shipping-Shipping",
  "billing_address_display":  "A401 Example House\nExampleton\nGujarat...",
  "shipping_address_display": null
}
```

Two clearly separated concerns:

| Field | Type | Meaning |
|---|---|---|
| `*_address_name` | `string \| null` | **identifier** — the linked Address master. For "use this again" style actions. Points at the CURRENT master, which may since have been edited or deleted. **Never render this as the order's address.** |
| `*_address_display` | `string \| null` | **historical display** — plain text, from the order's own immutable order-time snapshot. This is what the order was placed against, and what an invoice must show. |

**`*_address_display` is plain text with real newlines — never HTML.** Render it
as text (e.g. `white-space: pre-line`, or split on `\n`). You must not need
`[innerHTML]`, and you should not use it: the value is data, not markup.

**The type never changes.** It is `string | null` in every case — normal,
legacy-fallback, and missing. It is never an object.

Where the value comes from:

- **normal orders** — the immutable Sales Order snapshot. The Address master is
  **not read at all**. Editing or deleting the address afterwards does not
  change the order.
- **legacy orders with a blank snapshot** — best-effort projection of the
  currently linked Address, as the same plain-text string.
- **legacy with the linked Address also gone** — `null`, and the rest of the
  order still renders.

## 9. Razorpay — the frontend's part

```
process_payment (razorpay)
  → { razorpay_key, order_id, amount (paise), currency }
  → load https://checkout.razorpay.com/v1/checkout.js
  → new Razorpay({ key, order_id, amount, currency, handler })
  → user pays in Razorpay's hosted modal
  → handler receives { razorpay_order_id, razorpay_payment_id, razorpay_signature }
  → POST verify_payment with exactly those three
  → show success only after verify_payment succeeds
```

Rules:

- **The frontend never verifies the HMAC.** The backend does, server-side,
  before any state change. Signature material is never exposed to the browser.
- **Never send an authoritative amount or currency** — the endpoint does not
  accept them.
- `razorpay_key` is the **publishable** key. The API secret never leaves the
  server and appears nowhere in any response.
- Pass `amount` through unchanged; it is already in paise.
- **Do not persist the token** in `localStorage` or `sessionStorage`. It lives in
  the URL for the life of the page.
- Do not redirect to any Frappe-hosted checkout page. YOB deliberately does not
  use Frappe's hosted flow.

A provider failure **after** local commitment returns `payment_provider_error`
with `details.retryable: true` and `details.sales_order`. **The order was not
rolled back** — offer a retry, do not report "order failed".

---

## 10. Security contract

**The frontend must NEVER:**

- store or read `sid`;
- use the payment token as a substitute session credential;
- require login for `/payment/<token>`;
- send customer, cart, order, amount, currency, address or contact into a
  token-authorized endpoint;
- calculate an authoritative payment amount;
- verify a Razorpay signature client-side;
- display a raw Frappe traceback (`exc`) or `_server_messages`;
- persist the payment token in web storage;
- reference the backend's internal service identity in any way.

**The frontend SHOULD:**

- display server-returned totals verbatim;
- follow the returned `payment_url` exactly;
- treat the token as sensitive (URL only, never logged);
- handle already-paid and revoked-token states as terminal;
- accept the server's cart reconciliation (`cart_updated`, `removed_items`,
  `price_updated_items`) and surface it;
- keep the public payment route outside the session guard.
