# Copyright (c) 2026, YOB and Shayona
"""A storefront page as its ordered, discriminated blocks.

WHAT A CLIENT RECEIVES
----------------------
Every block carries a machine `type` and ONLY the fields that type owns:

    image_banner · rich_text · banner_carousel · product_grid · promo_grid
    target_progress

No client should ever infer a block's kind from which nullable fields happen to
be populated, and no stale field from a previous type appears -- Phase 25B clears
those on save, and each projector reads only its own.

TWO PLACEMENT MECHANISMS, ONE PROJECTOR
---------------------------------------
A Block reaches a buyer two ways: on a `YOB Storefront Page` (`/pages/:slug`), or
in an application-owned slot on an existing route (Phase 25G). `project_block()`
is the ONE function both go through, so the wire payload cannot depend on which
mechanism placed the Block. A second projector would be a second contract, and
the client union would quietly grow a dialect.

What a placement DOES contribute is presentation: `section_style` -- the semantic
band the block sits in (Phase 25I) -- and `content_width` -- whether the block
spans that band or stays inside the fixed container (Phase 25K). Both are passed
IN rather than read from the Block, because the same Block may be muted and
contained on a page while running dark and full width on a route. The two are
independent, and no block-type projector sees either: presentation is common
metadata wrapped around the payload, never a branch inside one.

PRODUCT GRID IS NOT A QUERY ENGINE
----------------------------------
A grid is a stored, bounded question: one storefront Category, at most twelve
items, a sort the catalogue supports. Answering it is `list_items()` -- the same
Phase 22-24 service the catalogue itself uses -- so a grid inherits catalog
eligibility, variant-family collapse, selling UOM, warehouse and customer-specific
pricing whole. There is no Item query, no Item Price lookup, no Pricing Rule
evaluation and no variant logic in this file, and there must never be.

That also means grid output is CUSTOMER-SPECIFIC: it is priced through
`SellingContext` against the buyer's own price list. A fully hydrated page must
therefore never be cached across customers. See `docs/context.md`.

TARGET PROGRESS IS NOT A TARGET ENGINE EITHER (Phase 30B)
---------------------------------------------------------
A Target Progress block stores WHICH Target Rules a surface exposes and BETWEEN
WHICH DISPLAY DATES. Answering it is `target_progress.project_target_progress()`,
which READS the figures Phase 30A's scheduled job already stored. No achievement
is computed here, no UOM converted, no Sales Order queried, and no Target Rule
written. Opening a page must never trigger a recalculation.

Its output is customer-specific for a second reason: a block lists rules, and
which of them produce a card depends on whose targets exist. The no-caching rule
above therefore covers it too.
"""

import frappe
from frappe.utils import cint

from yob_storefront.services.storefront_destination import project_destination
from yob_storefront.utils.content_widths import normalise as normalise_width
from yob_storefront.utils.section_styles import normalise as normalise_style

BLOCK_TYPES = {
    "Image Banner": "image_banner",
    "Rich Text": "rich_text",
    "Banner Carousel": "banner_carousel",
    "Product Grid": "product_grid",
    "Promo Grid": "promo_grid",
    "Target Progress": "target_progress",
}

#: Block types whose payload is a statement ABOUT ONE CUSTOMER, and which
#: therefore cannot be projected for an anonymous visitor:
#:
#: * `product_grid` prices every card through that buyer's own SellingContext;
#: * `target_progress` is that buyer's own target performance.
#:
#: They are excluded by TYPE, before the projector runs, because the projectors
#: take `customer_doc` and would either fail or -- far worse -- answer with
#: somebody's figures. A page that holds one still serves its other blocks.
CUSTOMER_SCOPED_BLOCK_TYPES = frozenset({"product_grid", "target_progress"})

#: What a public, unauthenticated page may contain: everything else.
PUBLIC_BLOCK_TYPES = frozenset(set(BLOCK_TYPES.values()) - CUSTOMER_SCOPED_BLOCK_TYPES)

#: Grid sort label -> the listing service's own sort mode. Price sorting is absent
#: because ordering by price means pricing every candidate before choosing twelve.
SORT_MODES = {
    "Newest": "newest",
    "Name A-Z": "name_asc",
    "Name Z-A": "name_desc",
}

MAX_GRID_ITEMS = 12


def get_page(slug, customer_doc, allowed_types=None):
    """A published page and its blocks, or None.

    `customer_doc` is required because a page may hold Product Grids, and a priced
    card is meaningless without the buyer it was priced for.

    `allowed_types` narrows which block types may be projected at all. It is how
    the public (Guest) page keeps customer-scoped blocks out -- see
    `public_page()` below. `None` means every type, which is the authenticated
    behaviour and is unchanged.
    """

    page = frappe.db.get_value(
        "YOB Storefront Page", {"slug": slug, "enabled": 1},
        ["name", "slug", "title", "meta_title", "meta_description"], as_dict=True)

    if not page:
        return None

    rows = frappe.get_all(
        "YOB Storefront Page Block",
        filters={"parent": page.name, "parenttype": "YOB Storefront Page", "enabled": 1},
        fields=["block", "sequence", "idx", "section_style", "content_width"],
        order_by="sequence asc, idx asc", limit_page_length=0)

    blocks = []

    for row in rows:
        projected = project_block(row.block, customer_doc, row.section_style,
                                  row.content_width, allowed_types=allowed_types)
        if projected:
            blocks.append(projected)

    return {
        "slug": page.slug,
        "title": page.title,
        "meta_title": page.meta_title,
        "meta_description": page.meta_description,
        "blocks": blocks,
    }


def public_page(slug):
    """A published page for an UNAUTHENTICATED visitor (Phase 35A).

    The same projection the authenticated page uses, with two differences, both
    of them restrictions:

    * no customer, so nothing can be priced or personalised;
    * `PUBLIC_BLOCK_TYPES` only, so a merchant who drops a Product Grid or a
      Target Progress block onto a legal page publishes neither.

    Publishing is still `enabled = 1` and nothing else, so an unpublished page
    is `None` here exactly as it is for a signed-in buyer.
    """

    return get_page(slug, None, allowed_types=PUBLIC_BLOCK_TYPES)


def project_block(block_name, customer_doc, section_style=None, content_width=None,
                  allowed_types=None):
    """One block as its discriminated payload, or None when unusable.

    `section_style` and `content_width` are the PLACEMENT's presentation keys --
    the band this block sits in, and whether the block spans that band or stays
    inside the fixed container. They are the only things a placement contributes
    to the payload, they are independent of each other, and they are applied
    here, once, so that:

    * every block type carries both without any type learning about them (a
      `product_grid` projector that knew what `dark` or `full_width` meant would
      be the start of presentation logic, which is Angular's job, not ours);
    * a Page and a system route project the SAME block differently by passing
      different keys, rather than by having different projectors.

    Blank or unrecognised values normalise to `default` and `contained`, so rows
    written before either field existed render exactly as they always did.
    """

    block = frappe.get_cached_doc("YOB Storefront Block", block_name)

    if not block.enabled or block.block_type not in BLOCK_TYPES:
        return None

    machine_type = BLOCK_TYPES[block.block_type]

    # Checked BEFORE the projector is called, never after: a customer-scoped
    # projector handed no customer would raise, and filtering the finished
    # payload would mean having already computed it.
    if allowed_types is not None and machine_type not in allowed_types:
        return None

    payload = {"type": machine_type, "block_name": block.block_name,
               "section_style": normalise_style(section_style),
               "content_width": normalise_width(content_width)}
    payload.update(PROJECTORS[machine_type](block, customer_doc))

    return payload


# =========================================================
# PROJECTORS -- each reads ONLY its own type's fields
# =========================================================

def _image_banner(block, customer_doc):
    return {
        "desktop_image": block.desktop_image or None,
        "mobile_image": block.mobile_image or None,
        "alt_text": block.alt_text or None,
        "desktop_height_px": cint(block.desktop_height_px) or None,
        "mobile_height_px": cint(block.mobile_height_px) or None,
        "destination": project_destination(block),
    }


def _rich_text(block, customer_doc):
    return {
        "title": block.content_title or None,
        # Already sanitised on save by the block controller. A client still
        # renders it through its own trusted-HTML policy; this is the first
        # boundary, not a licence to bypass the second.
        "html": block.content or "",
        "text_alignment": (block.text_alignment or "Left").lower(),
    }


def _banner_carousel(block, customer_doc):
    return {
        "auto_play": bool(cint(block.auto_play)),
        "interval_ms": cint(block.interval_ms) or None,
        "desktop_height_px": cint(block.desktop_height_px) or None,
        "mobile_height_px": cint(block.mobile_height_px) or None,
        # `idx` is the merchant's order and the only order there is.
        "slides": [_media_row(row) for row in block.slides],
    }


def _promo_grid(block, customer_doc):
    return {
        "cards_per_row": cint(block.cards_per_row) or None,
        "desktop_height_px": cint(block.desktop_height_px) or None,
        "mobile_height_px": cint(block.mobile_height_px) or None,
        "cards": [_media_row(row) for row in block.promo_cards],
    }


def _media_row(row):
    """A slide and a promo card share one shape, so they share one projector."""

    return {
        "desktop_image": row.desktop_image or None,
        "mobile_image": row.mobile_image or None,
        "title": row.title or None,
        "alt_text": row.alt_text or None,
        "destination": project_destination(row),
    }


def _product_grid(block, customer_doc):
    """The configured query, answered by the CATALOGUE, not by this module."""

    from yob_storefront.services.catalog_listing_service import (
        PricingContext,
        list_items,
    )

    payload = {
        "card_type": (block.card_type or "Square").lower(),
        "item_limit": cint(block.item_limit) or MAX_GRID_ITEMS,
        "category": None,
        "items": [],
    }

    category = frappe.db.get_value(
        "Category", block.storefront_category,
        ["name", "slug", "is_active", "is_group"], as_dict=True)

    if not category or not category.is_active or category.is_group:
        # The category was disabled or turned into a group after the block was
        # saved. An empty grid is the only safe answer: falling back to "all
        # products" would silently merchandise something nobody chose.
        return payload

    payload["category"] = category.slug

    limit = min(payload["item_limit"], MAX_GRID_ITEMS)
    ctx = PricingContext(customer_doc, qty=1)

    items, _has_more, _cursor, _scanned = list_items(
        ctx, category.name, terms=[], sort=SORT_MODES.get(block.sort_by, "name_asc"),
        page_size=limit, after_keys=None, scope_type="category",
        scope_value=category.slug)

    # Identical ListingCard rows to the catalogue's own: `price_state` "priced"
    # for a simple item, "select_options" for a variant family with every
    # monetary field null. No child variant is ever chosen to fabricate a price.
    payload["items"] = items

    return payload


def _target_progress(block, customer_doc):
    """The configured targets, resolved for THIS buyer (Phase 30B).

    Delegated whole, for the same reason a Product Grid delegates to
    `list_items()`: the figures belong to Target Management and this file must
    not learn how an achievement is computed. Nothing is recalculated -- the
    service reads what Phase 30A's scheduled job already stored.

    `customer_doc` arrives from `get_storefront_customer(auth_context)` by way of
    `get_page` / `get_route_content`, so the buyer cannot be named by the request.
    """

    from yob_storefront.services.target_progress import project_target_progress

    return project_target_progress(block, customer_doc)


PROJECTORS = {
    "image_banner": _image_banner,
    "rich_text": _rich_text,
    "banner_carousel": _banner_carousel,
    "product_grid": _product_grid,
    "promo_grid": _promo_grid,
    "target_progress": _target_progress,
}


# =========================================================
# SYSTEM ROUTE CONTENT  (Phase 25G)
# =========================================================

def route_content(route_key, customer_doc):
    """Every slot of one application route, with its published blocks.

    ALL declared slots are returned, including empty ones. A stable shape is
    worth more to a client than a short response: `slots` can be walked without
    checking whether a key exists, and a slot that empties out reads as "nothing
    here today" rather than as a contract change.

    One query for the placements, then the SAME `project_block()` a Storefront
    Page uses. There is no route-specific block logic here and there must never
    be -- see the module docstring.
    """

    from yob_storefront.utils.system_slots import slot_keys

    placements = frappe.get_all(
        "YOB Storefront Content Placement",
        filters={"route_key": route_key, "enabled": 1},
        fields=["name", "slot_key", "block", "sequence", "section_style",
                "content_width"],
        # `name` breaks ties so two placements sharing a sequence still order
        # deterministically -- an arbitrary order would reshuffle between
        # requests and look like a rendering bug.
        order_by="sequence asc, name asc", limit_page_length=0)

    by_slot = {}

    for row in placements:
        by_slot.setdefault(row.slot_key, []).append(row)

    slots = []

    for slot in slot_keys(route_key):
        blocks = []

        for row in by_slot.get(slot, []):
            projected = project_block(row.block, customer_doc, row.section_style,
                                      row.content_width)

            # None means the Block is disabled or of a type this release cannot
            # draw. Skip it: never substitute another Block, and never fall back
            # to anything. The merchant's other content still renders.
            if projected:
                blocks.append(projected)

        slots.append({"key": slot, "blocks": blocks})

    return {"route_key": route_key, "slots": slots}
