# Phase 35 — Angular handoff: branding, footer and public pages

**Backend baseline:** `yob_storefront` Phase 35A + 35B (on top of `0ba1f4d`)
**OpenAPI:** `3.15.0` → `3.16.0` (35A) → **`3.17.0`** (35B) — additive only
**Angular baseline:** `52302b9` — no Angular file was touched by either phase.

Everything here is **additive and backward compatible**. A storefront that
ignores all of it behaves exactly as it does today, and every new setting is
blank on an unconfigured site.

---

## 0. Which endpoints, for which shell

This is the decision that matters, and 35B exists because it was missing.
`cms.get_config` and `cms.get_menu` require storefront application access, so a
signed-out page could not render the merchant's own shell at all.

| | **Authenticated shell** | **Anonymous / public shell** |
| --- | --- | --- |
| Branding | `cms.get_config` | `cms.get_public_config` |
| Menus | `cms.get_menu` (any enabled menu) | `cms.get_public_menu` (designated menus only) |
| Page content | `cms.get_page` | `cms.get_public_page` |

**Nothing on the left changed.** `cms.get_config` and `cms.get_menu` keep their
application gate and their full responses; the public column is a separate, and
strictly smaller, projection. Switch columns on whether a storefront session
exists, not on which route you are rendering.

Where a public page is viewed BY a signed-in buyer, either column works. Prefer
the authenticated one so the buyer keeps the shell they already have.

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

### `cms.get_public_config` — the same branding, for a visitor (35B)

```
GET /api/method/yob_storefront.api.cms.get_public_config
```

```jsonc
{
  "store_name":       "Shayona Technology",
  "store_logo":       "/files/logo.png",
  "footer_copyright": "© {year} Shayona Technology. All rights reserved.",
  "footer_menu":      "footer"
}
```

**Exactly** those four keys, always present, each `null` when unconfigured, and
every value identical in meaning to the authenticated `get_config`. It carries
none of the other config fields — no company, warehouse, currency, price list,
payment configuration or domain — and that is deliberate, not an oversight.

### `cms.get_public_menu` — the designated public menu (35B)

```
GET /api/method/yob_storefront.api.cms.get_public_menu?menu_key=footer
```

Same response shape and publishing rules as `cms.get_menu`. See §2c.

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

`store_logo` already exists in `get_config` — and now in `get_public_config`
too, with the same value — and already ships a **site-relative** path
(`/files/...`). If the header still renders a bundled asset, switch it to
`store_logo` from whichever config the current shell loaded, and keep the
bundled logo as the fallback when it is `null`.
Do not prefix it with an origin: it is same-origin by design, which is what lets
one build serve any deployment.

### 2b. Footer copyright

Render `footer_copyright` when it is non-null (same field and semantics in
both config endpoints). **The storefront resolves
`{year}`** — the backend returns the string exactly as the merchant typed it and
will never substitute a date:

```ts
text.replace('{year}', String(new Date().getFullYear()))
```

Render nothing when it is null. Do not invent a default copyright line.

### 2c. Footer menu

`footer_menu` is a **`menu_key`**, not a docname, and it comes from whichever
config endpoint the current shell used. Pass it straight to the matching menu
endpoint:

```
authenticated:  GET …cms.get_menu?menu_key={config.footer_menu}
anonymous:      GET …cms.get_public_menu?menu_key={public_config.footer_menu}
```

There is no footer-specific menu MODEL, and both responses are the identical
menu tree you already render — one renderer serves both. Skip the call when
`footer_menu` is null, and render no footer menu if it answers `menu_not_found`
(that is how a merchant disables it).

`get_public_menu` answers only for menus the merchant designated public — today
the one selected as the footer menu. It is deliberately NOT a public
`get_menu`: opening that endpoint would publish the whole category navigation
to anyone who guessed a key. A key that is not public, a disabled menu and an
unknown menu all answer the same `menu_not_found`, so do not branch on the
difference.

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

* `cms.get_config`, `cms.get_page`, `cms.get_menu`, `cms.get_route_content` —
  untouched by both phases: same authentication, same shapes. 35B added public
  siblings beside them rather than weakening any of them.
* The `ContentBlock` union, `section_style`, `content_width` — unchanged.
* The Menu Item destination model — `Storefront Page` was already a destination
  type; no new type was added.
* `default_terms_page` / `default_privacy_page` in `get_config` — were still
  present and `null` at the time of this phase. They were **dead configuration**
  (links to Frappe `Web Page` that nothing resolves) and were **not** the
  mechanism for this phase.

  **They were REMOVED in Phase 36C / OpenAPI 3.18.0.** See
  `PHASE-36C-ANGULAR-HANDOFF.md`; this paragraph is kept as the record of what
  the contract said when Phase 35A shipped.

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
