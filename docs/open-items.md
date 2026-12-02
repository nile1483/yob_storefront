# YOB Storefront Open Items

| Priority | Item | Required action |
| --- | --- | --- |
| Blocking | Customer/storefront isolation model | Approve separate-site versus in-site model and add cross-customer tests |
| High | Guest payment token/HMAC lifecycle | Document issuer, expiry, uniqueness, signed data, replay prevention, amount/currency validation, and idempotency |
| High | Storefront direct dependency list | Scan current imports/metadata and declare only confirmed dependencies |
| Medium | Historical missing SPA endpoints | Confirm current SPA; remove calls or approve/implement contracts |
| Medium | Payment Method field-name mismatch | Inspect JSON/query, add failing test, then fix compatibly |
| Medium | Stale/unwired Custom Field fixture | Compare live metadata, source fixture, and hooks; approve export/migration |
| Medium | Historical Workspace identity (`YOB` versus target label) | Inspect stored/source Workspace; preserve or migrate through an approved change |
| Medium | Payment log retention/privacy | Define access, retention, export, deletion/anonymization, and secret masking |
| High | `test_collection_status_projection` leaks committed fixtures into the test site | Add a commit guard to `ProjectionBase`; see "Deferred from Phase 36A.1" below |
| Low | Three `test_gateway_preflight` response-contract assertions are stale | Test-only correction; see "Deferred from Phase 36A.1" below |

## Phase 24A variant decisions — APPROVED and implemented in 24B

| # | Decision | Outcome |
| --- | --- | --- |
| 1 | Product page model | one page per FAMILY; simple Items unchanged |
| 2 | Listing model | one card per family, `price_state = select_options`, no invented price |
| 3 | Addressing | slug belongs to simple Items and families; variants carry none; patch + uniqueness hook |
| 4 | Unavailable combinations | server sends only real combinations; clients disable the rest |
| 5 | Resolution | `catalog.resolve_variant` published, returning the full resolved detail |

Recorded 2026-08-20. See `context.md`, "Variant products (Phase 24A audit, Phase 24B build)".

## Deferred from Phase 36A.1 — recorded 2026-12-02

Both items were found by running two suites that the Phase 36A regression set
did not include (`test_payment_lifecycle`, `test_gateway_preflight`). **Both
reproduce at `f19aa864fe25f9dc9b49d6adbe11da31938f114d`**, proven by stashing all
Phase 36A.1 work and re-running against that commit, so neither was caused by
Phase 36A.1 and neither is touched by it. Item 1 was introduced in Phase 36A;
item 2 predates Phase 34.

### 1. `test_collection_status_projection` leaks committed fixtures

**Priority: High. A test-isolation defect introduced in Phase 36A, not a
business-logic defect.** It produces false failures in unrelated suites and
corrupts `test.localhost` cumulatively.

**It was first reported, by me, as a possible target-calculation defect. That
was wrong.** `services/target_achievement.py:294` does filter
`so.docstatus = 1`, and it works correctly -- an empty date window returns
`0.0`. Nobody should investigate target calculation for this. The measurements
below are the correction.

| | |
| --- | --- |
| Leaking suite | `yob_storefront/tests/test_collection_status_projection.py` |
| Leaking fixture | `ProjectionBase.setUp` -> `fx.make_sales_order(qty=4)`, which SUBMITS the order |
| Trigger | `BackfillCase`'s 4 tests each call `backfill_collection_status.execute()` |
| Mechanism | `yob_storefront/patches/v1_0/backfill_collection_status.py:75,77` calls `frappe.db.commit()` |
| Rate | **4 submitted Sales Orders permanently committed per suite run** |
| Visible as | `test_payment_lifecycle.py:956` -> `AttemptOrdersDoNotCountTowardTargetsCase.test_an_unpaid_attempt_contributes_nothing_to_achievement` |

**Why the commit defeats the cleanup.** `ProjectionBase` isolates with
`self.addCleanup(frappe.db.rollback)` and no savepoint. A real
`frappe.db.commit()` inside the test ends the transaction, so the cleanup
rollback has nothing left to undo and everything created in `setUp` -- including
a SUBMITTED Sales Order -- persists.

This is the hazard `LifecycleCase` already guards against, and its comment at
`tests/test_payment_lifecycle.py:108` records the same class of leak happening
once before:

> the Razorpay path contains a deliberate `frappe.db.commit()` before the
> provider call. A test that reaches it executes a REAL commit, which ends the
> transaction and makes the savepoint below meaningless -- this leaked a Sales
> Order, a committed Cart and a superseded Payment Request into the test site
> once before it was caught and cleaned up.

`ProjectionBase` does not inherit that guard, because it is a plain
`unittest.TestCase`.

**Reproduction — attribution**

```bash
bench --site test.localhost run-tests --app yob_storefront \
  --module yob_storefront.tests.test_collection_status_projection
```

Count `Sales Order` rows with `docstatus = 1` before and after. Measured on
2026-12-02: `23 -> 27`. The same before/after measurement across eleven other
payment suites (`test_payment_cutover`, `test_payment_lifecycle`,
`test_gateway_preflight`, `test_collection_records`, `test_backend_payment_links`,
`test_payment_request_panel`, `test_pending_payments`, `test_commitment`,
`test_accounting_boundary`, `test_payment_collection_lifecycle`,
`test_public_payment_authorization`) leaked **0**, as did the new
`test_native_status_independence`.

**Reproduction — the resulting false failure**

```bash
bench --site test.localhost run-tests --app yob_storefront \
  --module yob_storefront.tests.test_payment_lifecycle
```

Measured on `test.localhost` on 2026-12-02: 22 leaked submitted Sales Orders for
`YOB Demo Buyer` dated today, whose item `base_net_amount` sums to exactly
`1100.0` -- exactly what `achieved_amount(customer="YOB Demo Buyer",
company="Shayona Technology", scope="Total Sales Order", from_date=today,
to_date=today)` returns. The same call over an empty window
(`2020-01-01..2020-01-02`) returns `0.0`. The test asserts `0.0` and read
`900.0` when it ran, i.e. 18 leaked orders at that moment: **the number grows
with every run**, which is the signature of accumulation rather than a
calculation defect.

**The fix (test-only; no production code).** Give `ProjectionBase` the same
commit guard `LifecycleCase` uses -- record `frappe.db.commit` instead of
executing it, and wrap each test in a savepoint:

```python
self.commits = []
self._commit_patch = patch.object(
    frappe.db, "commit", side_effect=lambda: self.commits.append(True))
self._commit_patch.start()
self.addCleanup(self._commit_patch.stop)
```

`BackfillCase` must keep asserting that the patch *reaches* its commit boundary,
which `self.commits` makes possible -- so the guard adds coverage rather than
removing it. Do not remove the `frappe.db.commit()` calls from the patch itself:
a migration genuinely needs them.

**Also required: clean the leaked rows.** `test.localhost` holds 22+ committed
submitted Sales Orders for `YOB Demo Buyer`. They will keep breaking the target
assertion until removed, and they should be deleted as part of the same
test-only correction, after confirming none is real demo-seed data.

### 2. Three stale `test_gateway_preflight` response-contract assertions

**Priority: Low. Test-only correction. No production behaviour is involved.**

| Failing test | Assertion |
| --- | --- |
| `DelegatedOrderCreationCase.test_published_spa_contract_is_unchanged` | `test_gateway_preflight.py:575` |
| `EndpointPreflightCase.test_configured_gateway_still_completes_the_lifecycle` | `test_gateway_preflight.py:196` |
| `CreationClaimCase.test_published_contract_unchanged_by_hardening` | `test_gateway_preflight.py:853` |

All three fail identically:

```text
AssertionError: Items in the first set but not the second:
'reference_doctype'
'reference_name'
```

Each pins `set(response["data"])` to the **pre-Phase-34** key set. Phase 34
added `reference_doctype` and `reference_name` as the canonical reference pair
beside the deprecated `sales_order` alias, which is an **additive, intentional**
contract change recorded in the API changelog and in `openapi.json` 3.17.0. The
response is correct; the expectations are stale.

This is the same class of debt already corrected once, for
`test_public_payment_authorization::test_full_public_payment_as_guest`, in
commit `65232d4`. Fix these the same way: widen each expected key set to the
current Phase 34 contract and pin it, changing no production code and no
OpenAPI version.
