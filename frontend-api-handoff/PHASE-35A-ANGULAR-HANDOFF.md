# Phase 35A — Angular handoff: branding, footer and public pages

**Backend baseline:** `yob_storefront` Phase 35A (on top of `0ba1f4d`)
**OpenAPI:** `3.15.0` → **`3.16.0`** (additive only)
**Angular baseline:** `52302b9` — unchanged by this phase; no Angular file was touched.

Everything here is **additive and backward compatible**. A storefront that
ignores all of it behaves exactly as it does today, and every new setting is
blank on an unconfigured site.

---

## 1. What changed on the wire

### `cms.get_config` — two new optional fields

```jsonc
{
  "store_logo":       "/files/logo.png",                  // pre-existing, unchanged
  "footer_copyright": "© {year} Shayona Technology. All rights reserved.",  // NEW
  "footer_menu":      "footer"                            // NEW
}
```

Both are `null` when the merchant has configured nothing.

### `cms.get_public_page` — new, and the only guest endpoint without a token

```
GET /api/method/yob_storefront.api.cms.get_public_page?slug=privacy-policy
```

Same response shape as the existing `cms.get_page`:

```jsonc
{
  "slug": "privacy-policy",
  "title": "Privacy Policy",
  "meta_title": "Privacy Policy | YOB",
  "meta_description": "How we handle your data.",
  "blocks": [ /* the same discriminated ContentBlock union you already render */ ]
}
```

---

## 2. Angular work required

### 2a. Logo — probably nothing

`store_logo` already exists in `get_config` and already ships a **site-relative**
path (`/files/...`). If the header still renders a bundled asset, switch it to
`config.store_logo` and keep the bundled logo as the fallback when it is `null`.
Do not prefix it with an origin: it is same-origin by design, which is what lets
one build serve any deployment.

### 2b. Footer copyright

Render `config.footer_copyright` when it is non-null. **The storefront resolves
`{year}`** — the backend returns the string exactly as the merchant typed it and
will never substitute a date:

```ts
text.replace('{year}', String(new Date().getFullYear()))
```

Render nothing when it is null. Do not invent a default copyright line.

### 2c. Footer menu

`config.footer_menu` is a **`menu_key`**, not a docname. Pass it straight to the
menu endpoint you already use for the header:

```
GET /api/method/yob_storefront.api.cms.get_menu?menu_key={config.footer_menu}
```

There is no footer-specific menu API, and the response is the identical menu
tree you already render. Skip the call when `footer_menu` is null, and render no
footer menu if it answers `menu_not_found` (that is how a merchant disables it).

The agreed footer presentation — **top level only, horizontal, centred, no
dropdown** — is entirely Angular's. The backend returns the same nested tree as
any other menu; ignore `children` in the footer renderer rather than asking the
backend for a flattened shape.

### 2d. Public legal / information pages

This is the real work. One decision is already made; the other is which endpoint
to call.

**Route shape — decided: `/pages/:slug`.** A `storefront_page` destination
projects `{ type: "storefront_page", target: "<slug>", href: null }`. `href` is
null on purpose — the backend has never owned the SPA's page route, and `target`
is the **page slug only**:

```
target = "privacy-policy"   ->   navigate to /pages/privacy-policy
```

Angular builds the `/pages/` prefix; the backend does not store it, so the route
can change without a data migration. The namespace is unchanged from Phase 25C.

```
/pages/privacy-policy
/pages/terms-and-conditions
/pages/about-us
```

**Do not introduce a generic root `/:slug` route in this phase.** A root
catch-all is broader than necessary and would compete with existing and future
storefront paths — products, categories, account, orders, payment and other
reserved routes — forcing a reserved-word list that the explicit `/pages/`
namespace makes unnecessary.

**Do not hardcode Privacy Policy or Terms & Conditions as special cases.** Every
Storefront Page uses this one mechanism, so a merchant may add About Us, Contact
Us or Shipping Policy with no backend or frontend change.

**Which endpoint.** Call `get_public_page` when the visitor may be anonymous
(which is the whole point of a privacy policy), and keep using `get_page` only
where a signed-in buyer should see customer-specific blocks. The public endpoint
silently omits `product_grid` and `target_progress` blocks, so a page that
renders through both will legitimately show fewer blocks to a visitor.

---

## 3. What did NOT change

* `cms.get_page`, `cms.get_menu`, `cms.get_route_content` — untouched, same
  authentication, same shapes.
* The `ContentBlock` union, `section_style`, `content_width` — unchanged.
* The Menu Item destination model — `Storefront Page` was already a destination
  type; no new type was added.
* `default_terms_page` / `default_privacy_page` in `get_config` — still present
  and still `null`. They are **dead configuration** (links to Frappe `Web Page`
  that nothing resolves) and are **not** the mechanism for this phase. Do not
  start consuming them; their removal is proposed as separate cleanup.

---

## 4. Merchant setup, for the record

1. **Settings → YOB Store Settings → Store Identity** → upload **Store Logo**
   (it must be a *public* file; a private attachment is now refused at save).
2. **Footer** → type **Footer Copyright**, pick a **Footer Menu**.
3. Create a **YOB Storefront Page** with slug `privacy-policy`, a Rich Text
   block, and **Published** ticked.
4. Create a **YOB Storefront Menu** (e.g. key `footer`), add **Menu Items** of
   type **Storefront Page** pointing at those pages.
5. Select that menu as the **Footer Menu**.

No code change is needed per customer, and nothing above requires a rebuild.
