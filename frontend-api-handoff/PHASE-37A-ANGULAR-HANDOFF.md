# Phase 37A — Angular handoff: store favicon

**OpenAPI 3.19.0.** Backend only; no Angular file was modified by this phase.

One additive field. Everything else in Phase 37A is Desk-side (payment link
validity, native-email suppression, reminder CC/BCC, PDF attachments, generated
HTML) and has no storefront contract impact.

---

## `store_favicon` on both config endpoints

```diff
  {
    "store_name": "...",
    "store_logo": "/files/logo.svg",
+   "store_favicon": "/files/favicon.ico",
    "footer_copyright": "...",
    "footer_menu": "footer"
  }
```

Present on **`cms.get_config`** (authenticated) and **`cms.get_public_config`**
(guest), so the signed-out shell can set it too.

| | |
| --- | --- |
| Type | `string \| null` |
| Value | site-relative URL, e.g. `/files/favicon.ico` |
| `null` when | nothing configured, **or** the stored file is private/unverified |
| Formats | `.ico`, `.png`, `.svg` |

It is published through the same `public_logo_url` rule as `store_logo`: a
private attachment, or a path with no `File` row behind it, publishes as `null`
rather than leaking a path a visitor cannot read. So `null` is a normal value,
not an error.

### What to do

1. Add `readonly store_favicon: string | null;` to `StoreConfig`
   (`src/app/domains/content/contracts/store-config.types.ts`) and to the
   mirrors that construct one — `store-config.testing.ts`,
   `store-config.spec.ts`, `src/mock-api/fixtures/cms.fixture.ts`.
2. When it is non-null, point the document's icon link at it:

   ```ts
   const link = document.querySelector<HTMLLinkElement>('link[rel="icon"]');
   if (link && config.store_favicon) link.href = config.store_favicon;
   ```

3. **Keep the bundled fallback for `null`.** An unconfigured merchant must still
   get an icon; do not clear the existing one.

Nothing else moved: no endpoint, parameter, method, status code, error code or
envelope field changed, and `/pages/:slug`, the footer menu and the logo are
untouched.

---

## Contract mirror synchronisation

| Source (`yob_storefront/frontend-api-handoff/`) | Angular mirror |
| --- | --- |
| `openapi.json` (**3.19.0**) | `docs/api-handoff/openapi.json`, `reference/api/` |
| `API-CHANGELOG.md` | `docs/api-handoff/` |
| `FRONTEND-CONTRACT.md` | `docs/api-handoff/` |
| `examples/catalog/get-config-success.json` | `docs/api-handoff/examples/catalog/` |
| this file | `docs/api-handoff/` |

## Still outstanding from Phase 36C

The hardcoded `Terms` footer link, the placeholder `/terms` route and its
component are still scheduled for removal — see
`PHASE-36C-ANGULAR-HANDOFF.md`. Unrelated to this phase, repeated so it is not
lost.
