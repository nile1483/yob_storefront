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
| Medium | `test.localhost` Redis queue saturated at 600 jobs with no worker draining it | Causes `QueueOverloaded` errors in `rename_doc` tests; needs `bench purge-jobs` or a running worker |

## Phase 24A variant decisions — APPROVED and implemented in 24B

| # | Decision | Outcome |
| --- | --- | --- |
| 1 | Product page model | one page per FAMILY; simple Items unchanged |
| 2 | Listing model | one card per family, `price_state = select_options`, no invented price |
| 3 | Addressing | slug belongs to simple Items and families; variants carry none; patch + uniqueness hook |
| 4 | Unavailable combinations | server sends only real combinations; clients disable the rest |
| 5 | Resolution | `catalog.resolve_variant` published, returning the full resolved detail |

Recorded 2026-08-20. See `context.md`, "Variant products (Phase 24A audit, Phase 24B build)".

## Deferred from Phase 36A.1 — recorded 2026-12-02, corrected in Phase 36A.2

**STATUS.** Both code defects below were corrected in Phase 36A.2 (test-only).
What remains open is the leaked DATA already sitting on `test.localhost`, which
needs approval before anything is deleted or cancelled. The history is kept
because the misdiagnosis in item 1 is worth not repeating.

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

## Phase 36A.2 outcome — recorded 2026-12-02

**Both code corrections are complete and verified.**

### Test isolation — FIXED

`ProjectionBase` now installs the same commit guard `LifecycleCase` uses:
`frappe.db.commit` is recorded rather than executed, and each test runs inside
its own savepoint with a full-rollback fallback. The guard is installed before
any fixture is created, and lifted last, after the transaction is unwound.

The production migration patch was **not** modified. Two new tests keep the
commit OBSERVABLE so the guard cannot conceal a transaction defect:

* `BackfillCase.test_the_backfill_commits_its_work` -- the patch must still
  reach its commit boundary, or a large table would run in one transaction and
  replay entirely if interrupted;
* `BackfillCase.test_an_incomplete_backfill_still_commits_before_it_raises` --
  the deliberate partial-commit-then-raise behaviour stays pinned, so a later
  change cannot move the raise ahead of the commit unnoticed.

Verified by three consecutive runs of the suite with before/after counts on
every related DocType: **no accumulation** (31 submitted Sales Orders, 31
Payment Requests, 8 collection records, unchanged across all three), 32 tests
passing each run.

### Gateway contract assertions — FIXED (five, not three)

**The complete app run found two more of the same defect** in
`tests/test_gateway_foundation.py`, a module the 17-suite payment sweep never
covered: `ParityCase.test_razorpay_process_payment_response_is_unchanged`
(line 249) and `...test_razorpay_verification_response_is_unchanged` (line 268).
Both pre-date Phase 36A.1 and fail with the identical missing pair. Leaving
them would have defeated this phase's own purpose, so all five are corrected
together.

Both published key sets now live in `tests/payment_fixtures.py`, which imports
no test module and can therefore be the single source of truth:

| Endpoint | Published keys |
| --- | --- |
| `process_payment` | `payment_method`, `razorpay_key`, `order_id`, `amount`, `currency`, `reference_doctype`, `reference_name`, `sales_order`, `payment_request` |
| `verify_payment` | `reference_doctype`, `reference_name`, `sales_order`, `payment_request`, `payment_id` |

Each verified against **two sources that agree**: the OpenAPI 3.17.0 documented
200 examples, and the implementation (`api/payment._client_response` and
`services/payment_service.process_success_payment`, the only places each shape
is built).

Five copies across three modules had drifted independently; there is now one.
The comparison remains **exact set equality**, deliberately not a subset test --
a subset would let a future field appear unnoticed, which is the opposite of
what a published-contract test is for. No API implementation and no OpenAPI
version changed. Every test keeps its own assertions (no `integration_request`
leak, no `sales_order` in error details, and the per-field amount, currency and
key checks in `ParityCase`).

### Customer target achievement — NOT a business-logic defect

Confirmed by running the real test in-process against a clean state, with the
leaked orders neutralised inside a rolled-back savepoint:

| | |
| --- | --- |
| Contaminated achievement for today | `1500.0` (30 leaked orders x 50.0) |
| Same, with the 30 leaked orders neutralised | **`0.0`** |
| `AttemptOrdersDoNotCountTowardTargetsCase` (2 tests) | **passed, 0 failures, 0 errors** |
| Submitted orders present afterwards | 31 -- nothing was deleted |

`services/target_achievement.py:294` filters `so.docstatus = 1` correctly.
Customer target calculation was not modified and needs no change.

## Phase 36A.2 — verified test-data cleanup, recorded 2026-12-02

**Completed on `test.localhost` only.** A full backup was taken immediately
before (`20261202_181712-test_localhost-database.sql.gz`, 2.9 MiB, with files).

### Removed — exactly the approved inventory

| DocType | Count | Names |
| --- | --- | --- |
| Sales Order | 30 | `SAL-ORD-2026-00006` … `SAL-ORD-2026-00035` |
| Payment Request | 30 | `ACC-PRQ-2026-00002` … `ACC-PRQ-2026-00031` |
| YOB Payment Record | 8 | `fl4es473fu`, `g324832oo2`, `ojtk0gkuud`, `pv2mejdaum`, `kble5sj593`, `unnv41t1rs`, `nu6tmipdcl`, `0neb671lo2` |

Order: records -> requests -> cancel order -> delete order, using
`frappe.delete_doc` and `doc.cancel()` only. No direct SQL deletion, no
docstatus rewriting, no `force=True`.

### Verified afterwards

| Check | Result |
| --- | --- |
| Approved records still present | 0 of 68 |
| Sales Order / Payment Request / YOB Payment Record | 1 / 1 / 0 |
| Preserved `SAL-ORD-2026-00001`, `ACC-PRQ-2026-00001`, `CART-2026-08-0002` | all present |
| Accounting + stock (Payment Entry, Journal Entry, GL Entry, Sales Invoice, Delivery Note, Stock Ledger, Stock Reservation, PE Reference, Razorpay Log) | all 0, unchanged |
| Dangling references (requests, records, carts, Dynamic Links) | none |
| `achieved_amount` for today | **0.0** (was 1500.0) |
| `test_payment_lifecycle` run normally | **27/27 OK** |

### Residue left in place deliberately

Frappe audit side-tables were **not** cleaned, because the approval covered
only the inventoried business documents and scope must not be widened:

* 30 orphaned `Version` rows, written at 18:18:01 by the `cancel()` step;
* 104 orphaned `Comment` rows -- of which **70 are type `Deleted`**, which is
  Frappe's own audit trail *of* the deletion and should arguably be kept.

### Process defect worth not repeating

The cleanup ran under `CLEANUP_DRY_RUN=1`. **`bench console` does not honour
`SystemExit`**: it logged the exception and continued to the following
statements, and it split the script into cells such that `out` was never bound,
so the `say()` logger raised `NameError` on every call and the in-script
signature verification never executed either. The literal name lists did bind,
so the delete loops ran against exactly the approved sets.

The outcome was correct only because the verification had already been done
OUTSIDE the script -- all 68 documents checked individually beforehand -- and
because the backup was taken first. The guard itself protected nothing.

#### STANDING RULE: guarded destructive scripts run as a module, never in the console

A script that deletes, cancels or otherwise mutates stored business documents
MUST be written as an importable module and invoked with
`bench --site <site> execute <dotted.path>`, never piped into `bench console`.
`bench console` is an IPython session: it splits input into cells, swallows
`SystemExit`, keeps executing after an exception, and can leave earlier
assignments unbound -- so every guard placed before the destructive block can
be skipped while the destructive block still runs.

Its safeguards must be FAIL-CLOSED, meaning the destructive path is unreachable
unless each check has demonstrably passed. Minimum requirements:

1. **Default to refusing.** Destruction happens only when an explicit argument
   asks for it (`execute ... --kwargs '{"confirm": true}'`); the absence of that
   argument is a dry run, and the dry run is the default.
2. **Raise, never exit.** Use `frappe.throw(...)` or a plain `raise` for every
   refusal. Never `SystemExit`, `sys.exit()` or `return` at module level as a
   guard -- the first is ignored by the console and the others are easy to
   bypass accidentally.
3. **Guard inside the function that destroys.** Put the site assertion, the
   inventory comparison and the signature checks in the same callable as the
   deletions, so no interpreter can reach the deletions without them.
4. **Assert the site by name**, and assert the selected set equals the approved
   inventory exactly -- not merely that it is a subset.
5. **Take a restorable backup first** (`bench --site <site> backup --with-files`)
   and record its filename in the audit output.
6. **Emit an audit record** of every document name touched, written to a file
   before the final commit, so a lost console session cannot lose the evidence.
7. **Verify after**, in the same run: approved records gone, preserved records
   present, no dangling references, no accounting or stock change.

The Phase 36A.2 cleanup satisfied 4, 5 and 7 only by accident of sequencing
outside the script. That is what this rule exists to prevent.

## Phase 36A.2 complete app regression — recorded 2026-12-02

```
Ran 1941 tests in 2589s
1937 passed | 0 failures | 2 errors | 2 skipped
```

Counts reconcile: 1937 + 2 + 2 = 1941. Document counts before and after the run
were identical (1 Sales Order, 1 Payment Request, 0 collection records, 2
Carts), so **no test data accumulated** -- the isolation fix holds across the
whole app, not just the affected suite.

All previously failing payment and target tests now pass: the five contract
assertions, the backfill isolation suite (32), and
`AttemptOrdersDoNotCountTowardTargetsCase`.

### The two errors are environmental, not regressions

Both were **proven independent of the Phase 36A.2 changes** by stashing all five
modified files and re-running at `8b4b644`, where they reproduce identically.

1. `test_storefront_runtime.MenuRuntimeCase.test_no_database_identity_leaks` --
   `frappe.exceptions.QueueOverloaded: Too many queued background jobs (600)`.
   `rename_doc` enqueues a background job, and this bench has no worker draining
   Redis, so jobs accumulated across repeated full-suite runs until Frappe
   refused more. Reproducible at clean HEAD. Clears with `bench purge-jobs
   --site test.localhost` or a running worker.
2. `test_payment_cutover.PaymentSecurityClosureCase.test_paid_request_cannot_start_another_charge`
   -- `checkout_token_expired`. **Passes 41/41 in isolation**, so it is
   order- or duration-dependent within a 43-minute single-transaction run, not a
   defect in the obligation logic.

`skipped=2` is unchanged from the pre-cleanup run and therefore stable. The
suite carries many documented conditional guards (`requires seed_demo_data`,
`needs a second Customer`, `is not configured on this bench`); the exact two
that fire were not pinned, and they pre-date this phase.
