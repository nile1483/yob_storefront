# Phase 36C — Angular handoff: retired legal-page configuration

**OpenAPI 3.18.0.** Backend only; no Angular file was modified by this phase.

One small contract removal and one cleanup opportunity in the footer. Nothing
about the footer is redesigned, and the merchant-configured footer menu is
untouched.

---

## 1. Two `cms.get_config` fields were removed

```diff
  {
    "store_name": "...",
    "store_logo": "...",
    "footer_copyright": "...",
    "footer_menu": "main-footer",
-   "default_terms_page": null,
-   "default_privacy_page": null,
    "allow_guest_purchase": 0,
    ...
  }
```

They were `Link` fields on `YOB Store Settings` pointing at Frappe's standard
`Web Page` DocType, published by `cms.get_config`, and **read by nothing** on
either side. Your own contract mirror already said so:

```ts
/** Dead configuration. See {@link default_terms_page}. */
readonly default_privacy_page: string | null;
```

**Breaking only in the formal sense** — the response lost two declared keys —
but no behaviour depended on them, so there is no fallback to write.

### Files that name them

| File | Change |
| --- | --- |
| `src/app/domains/content/contracts/store-config.types.ts` | delete both properties and the "Dead configuration" comments |
| `src/app/domains/content/store-config.testing.ts` | delete both keys |
| `src/app/domains/content/store-config.spec.ts` | delete both keys |
| `src/mock-api/fixtures/cms.fixture.ts` | delete both keys and the comment at ~line 1023 that explains why they are `null` |

A `StoreConfig` built from the two mirrors will then match the wire again.

---

## 2. The hardcoded `Terms` footer link can go

`src/app/shells/public/public-shell.ts` (~line 58):

```html
<a routerLink="/terms" class="underline underline-offset-4">Terms</a>
```

**Confirmed it has no separate application-level purpose.** The route exists and
loads a real component, but that component is a placeholder whose own comment
states the condition for its own replacement:

```ts
/**
 * Static legal content.
 *
 * The API exposes no page-content endpoints, so per the build plan this stays local
 * Angular content until a backend contract exists for it.
 */
```

```html
<h1>Terms</h1>
<p>Placeholder for terms and conditions.</p>
```

**That backend contract now exists** — `cms.get_public_page(slug)` shipped in
Phase 35A with the public `/pages/:slug` route — so the stated precondition is
met. The component carries no merchant content, no app-level terms of service,
no consent gate and no legal text of any kind. Nothing reads it, and nothing
links to it but the footer anchor above.

So it is redundant with the merchant-configured footer menu: a merchant who
publishes a Terms page as a `YOB Storefront Page` and adds it to the footer menu
gets a real page at `/pages/terms`, while this anchor points at a placeholder
the merchant cannot edit.

### APPROVED DIRECTION — remove all three, and add no redirect

Decided and approved, not left open:

1. remove the hardcoded `Terms` anchor from `public-shell.ts`;
2. remove the `terms` route from `CONTENT_ROUTES`;
3. remove the `TermsPage` component and its file.

**Do NOT add a redirect from `/terms` to `/pages/terms`.** A redirect would
hardcode a merchant page slug in application code, which is the same mistake as
the anchor it replaced — the slug is the merchant's to choose, and asserting
`terms` would break for any merchant who named their page `terms-and-conditions`
or published none at all. One hardcoded merchant assumption is not fixed by a
different hardcoded merchant assumption.

So `/terms` will 404 after this change. That is the intended outcome: the
placeholder was never merchant content, so no real content becomes unreachable.
A merchant who wants that page publishes a `YOB Storefront Page` and adds it to
the footer menu, which gives it a real URL under `/pages/:slug`.

### Files to change

| File | Change |
| --- | --- |
| `src/app/shells/public/public-shell.ts` (~line 58) | delete the `Terms` anchor |
| `src/app/domains/content/content.routes.ts` | delete the `terms` route entry |
| `src/app/domains/content/pages/terms-page.ts` | delete the file |
| `src/app/app.routes.spec.ts` | drop the `/terms` guest-route specs (~lines 76–95) |
| `src/app/domains/content/route-slots.spec.ts` | remove `/terms` from `EXCLUDED` (~line 147) |

`CONTENT_ROUTES` keeps `session-unavailable`, so the content route group and its
doc comment survive — only the `terms` entry goes.

---

## 3. What is NOT changing

Explicitly, so nothing is read into the removal above:

* **`footer_menu` and `footer_copyright`** — unchanged, still published, still
  the mechanism. `cms.get_menu` / `cms.get_public_menu` are untouched.
* **`store_logo`** — unchanged, including the public-file rule from Phase 35A.1.
* **`YOB Storefront Page`** — content model untouched.
* **Public and authenticated page access** — unchanged.
* **`/pages/:slug`** — the routing contract is unchanged. A `storefront_page`
  menu destination still carries the **slug only** in `target` and a null
  `href`; Angular still builds the route.
* **Header navigation** — untouched.
* **Payments and payment reminders** — untouched.
* **No footer redesign.** Layout, styling and ordering are yours and were not
  touched.

---

## 4. The architecture this settles

```text
content        YOB Storefront Page              published, slug-addressed
footer links   YOB Storefront Menu              merchant decides which appear
active menu    YOB Store Settings.footer_menu   merchant names the menu
public route   /pages/:slug                     Phase 35A
```

There is no separate default-Terms or default-Privacy configuration and no
hardcoded merchant legal link in the footer. One way to publish a legal page.

---

## 5. Contract mirror synchronisation

Copy into the Angular repo as usual:

| Source (`yob_storefront/frontend-api-handoff/`) | Angular mirror |
| --- | --- |
| `openapi.json` (**3.18.0**) | `docs/api-handoff/openapi.json`, `reference/api/` |
| `API-CHANGELOG.md` | `docs/api-handoff/` |
| `FRONTEND-CONTRACT.md` | `docs/api-handoff/` |
| `examples/catalog/get-config-success.json` | `docs/api-handoff/examples/catalog/` |
| this file | `docs/api-handoff/` |

Check the mirror's own version marker, if it carries one, reads 3.18.0 after the
copy.

**Existing Frappe `Web Page` records were not deleted.** A merchant with content
there can copy it into a `YOB Storefront Page`; nothing was migrated
automatically, because the two models are not equivalent and guessing a slug
would be worse than asking.
