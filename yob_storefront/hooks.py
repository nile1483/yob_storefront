app_name = "yob_storefront"
app_title = "YOB Storefront"
app_publisher = "shayona"
app_description = "YOB Storefront"
app_email = "anand@shayona.biz"
app_license = "mit"

# Apps
# ------------------

# yob_core and yob_auth MUST be installed first. Storefront authentication and
# application-access authorization live entirely in yob_auth; this app has
# no independent password/OTP/session implementation and must fail loudly
# rather than fall back to any legacy local auth.
#
# yob_core is listed explicitly rather than left implicit behind yob_auth,
# because yob_storefront imports it directly (see api/response.py).
required_apps = [
    "yob_core",
    "yob_auth",
    "erpnext",
    "payments",
    "india_compliance",
]

# Shown as a tile on the /apps screen. The Desk entry point itself is the
# Desktop Icon + Workspace Sidebar pair in desktop_icon/ and workspace_sidebar/,
# which Frappe imports from disk on `bench migrate` (frappe.model.sync).
#
# Frappe serves everything under public/ from /assets/<app>/, preserving the
# path inside it -- so public/images/yob-app-icon.png is
# /assets/yob_storefront/images/yob-app-icon.png. The wordmark at
# public/logo.png is still served (and still used elsewhere); it is simply not
# the launcher tile any more. The route is the v16 desk path; /app/* only
# redirects there.
add_to_apps_screen = [
	{
		"name": "yob_storefront",
		# A dedicated SQUARE mark (Phase 37A). The full wordmark logo was
		# rendered at launcher size and read as an illegible smudge; this is
		# the same brand mark cropped to a square, source-controlled in the
		# app rather than uploaded as site data.
		"logo": "/assets/yob_storefront/images/yob-app-icon.png",
		"title": "YOB Storefront",
		# `yob-storefront`, not `yob_storefront`: the desk keys its workspace map
		# with `frappe.router.slug(name)` (frappe/public/js/frappe/desk.js), and
		# slug() lowercases and turns SPACES INTO HYPHENS. The Workspace is
		# "YOB Storefront", so an underscored route matches no workspace and the
		# app icon opens nothing.
		"route": "/desk/yob-storefront"
	}
]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
app_include_css = "/assets/yob_storefront/css/yob.css"
app_include_js = "/assets/yob_storefront/js/yob.js"

# Desk behaviour ships as APP-OWNED FILES, not Client Script records. A Client
# Script is mutable site data: it can be edited or deleted in production, it does
# not arrive with a fresh install unless someone remembers the fixture, and it
# cannot be reviewed in a pull request. These files migrate with the app.
doctype_js = {
    # Customer gains a Target Management entry point (Phase 31A). A toolbar
    # button rather than `override_doctype_dashboards`, which would replace
    # ERPNext's whole Customer connections panel to add one YOB link.
    # A list for the same reason as Item below: two independent Customer
    # concerns, loaded together by Frappe without either owning the other.
    "Customer": [
        "public/js/customer_target_management.js",
        # Portal Users tab -> YOB Storefront Users. Renders an HTML custom field;
        # it persists nothing on Customer and writes only through
        # `desk.storefront_users`, so `YOB User Application Access` stays the one
        # source of truth and its role-sync hooks stay in charge of the role.
        "public/js/customer_storefront_users.js",
        # Settings tab -> Payment Reminder Settings -> Update Existing Payment
        # Requests (Phase 38.1). Confirms, then calls
        # `desk.payment_reminder.apply_recipient_update`; it decides nothing
        # itself and writes nothing to the Customer.
        "public/js/customer_reminder_recipients.js",
    ],
    # Payment Request > YOB Payment (Phase 34B). Renders an HTML custom field
    # from `desk.payment_request`; it stores no display values, and the public
    # link is built from the token plus the canonical base URL rather than
    # persisted. ERPNext's Payment Request remains the obligation.
    #
    # A LIST since Phase 36B, which added the reminder panel. Two independent
    # YOB concerns on one DocType, loaded together by Frappe without either
    # owning the other -- and extended here rather than by adding a second
    # "Payment Request" key, which a dict literal would silently discard.
    "Payment Request": [
        "public/js/payment_request_panel.js",
        "public/js/payment_request_reminders.js",
    ],
    # One click from a transaction to ITS Payment Requests. ERPNext already
    # links them in its own dashboards, so this adds the filtered list rather
    # than overriding that panel -- and never a public link, because one
    # reference can carry several requests.
    "Sales Order": "public/js/transaction_yob_payments.js",
    "Sales Invoice": "public/js/transaction_yob_payments.js",
    # A list: Frappe accumulates doctype_js values and loads every file, so the
    # filter grid helper and the Product Content launcher stay separate concerns.
    "Item": [
        "public/js/item_storefront_filters.js",
        "public/js/item_storefront_content.js",
    ],
    # Dependent Route -> Position picker. Convenience only; the placement
    # controller re-validates the pair against the same registry on save.
    "YOB Storefront Content Placement":
        "public/js/yob_storefront_content_placement.js",
    # Shows only the columns a table actually uses. Presentation only; the
    # controller requires the labels and clears the unused cells.
    "YOB Storefront Product Table":
        "public/js/yob_storefront_product_table.js",
}

doctype_tree_js = {
    "YOB Storefront Menu Item": "public/js/yob_storefront_menu_item_tree.js",
}

# include js, css files in header of web template
# web_include_css = "/assets/yob_storefront/css/yob.css"
# web_include_js = "/assets/yob_storefront/js/yob.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "yob_storefront/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
doctype_list_js = {
    # Phase 36A. EXTENDS ERPNext's own Payment Request list settings; see the
    # file's header for why it must not replace them.
    "Payment Request": "public/js/payment_request_list.js",
}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "yob_storefront/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# automatically load and sync documents of this doctype from downstream apps
# importable_doctypes = [doctype_1]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "yob_storefront.utils.jinja_methods",
# 	"filters": "yob_storefront.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "yob_storefront.install.before_install"

# Registers the STOREFRONT application in yob_auth so a fresh install is
# functional. Grants no user access -- see yob_storefront/install.py.
after_install = "yob_storefront.install.after_install"
after_migrate = "yob_storefront.install.after_migrate"

# Uninstallation
# ------------

# before_uninstall = "yob_storefront.uninstall.before_uninstall"
# after_uninstall = "yob_storefront.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "yob_storefront.utils.before_app_install"
# after_app_install = "yob_storefront.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "yob_storefront.utils.before_app_uninstall"
# after_app_uninstall = "yob_storefront.utils.after_app_uninstall"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "yob_storefront.notifications.get_notification_config"

# Permissions
# -----------
# Permissions evaluated in scripted ways

# permission_query_conditions = {
# 	"Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

# Document Events
# ---------------
# Hook on document methods and events

#: Phase 36A projection handlers, named once so the five Payment Request events
#: cannot drift apart.
HOOK_COLLECTION_STATUS = (
    "yob_storefront.payments.collection_status_hooks.on_payment_request_change")
HOOK_REFERENCE_CANCELLED = (
    "yob_storefront.payments.collection_status_hooks.on_reference_cancelled")
HOOK_PROJECT_BEFORE_WRITE = (
    "yob_storefront.payments.collection_status_hooks.set_projection_before_write")
# Phase 36B. Keeps the stored reminder status and next-reminder date in step.
# A derived convenience pair: the sweep re-derives eligibility before sending,
# so a stale value can cause a reconsideration but never a message.
HOOK_REMINDER_SCHEDULE = (
    "yob_storefront.payments.reminder_hooks.refresh_reminder_schedule"
)

# Phase 37A requirement 9. Seeds `custom_payment_due_date` from the reference
# document on INSERT only, so it behaves as a default a human may then change
# or clear, not as a value the system keeps re-asserting.
HOOK_DEFAULT_PAYMENT_DUE = (
    "yob_storefront.services.payment_due_service.apply_default_due_date"
)

# Phase 37A. Sets `mute_email` on applicable Inward Customer Payment Requests
# while they are still drafts, so ERPNext's own `before_submit` finds it
# already set and skips its submission email. `validate` rather than
# `before_submit`: see the module docstring for why the ordering matters.
HOOK_SUPPRESS_NATIVE_EMAIL = (
    "yob_storefront.payments.native_email.suppress_native_email"
)

# Phase 38. Seeds the three reminder recipient lists from the Customer on
# INSERT only (a default, never re-asserted), and validates/canonicalises them
# on every save. The validator is also registered on
# `before_update_after_submit`, because all three fields are `allow_on_submit`
# and Frappe runs that event instead of `validate` on a submitted save -- which
# is the ordinary way these fields get edited.
HOOK_DEFAULT_REMINDER_RECIPIENTS = (
    "yob_storefront.services.reminder_service.apply_default_recipients"
)
HOOK_VALIDATE_REMINDER_RECIPIENTS = (
    "yob_storefront.services.reminder_service.validate_recipients"
)
HOOK_VALIDATE_CUSTOMER_RECIPIENTS = (
    "yob_storefront.services.reminder_service.validate_customer_recipients"
)
HOOK_REMINDER_REFERENCE = (
    "yob_storefront.payments.reminder_hooks.refresh_for_reference"
)
HOOK_DISCARDED = (
    "yob_storefront.payments.collection_status_hooks.on_payment_request_discarded")

doc_events = {
    # Keeps the YOB-managed `YOB Storefront Buyer` role in step with STOREFRONT
    # grants. Registered here (not in yob_auth) because yob_auth must never know
    # about a solution app; the handlers no-op for other applications.
    "YOB User Application Access": {
        "after_insert": "yob_storefront.permissions.storefront_role.on_application_access_update",
        "on_update": "yob_storefront.permissions.storefront_role.on_application_access_update",
        # after_delete, NOT on_trash. `frappe/model/delete_doc.py` runs
        # `on_trash` at line 176 and `delete_from_table` only at line 195, so a
        # handler that RECOMPUTES from the remaining rows still sees the row
        # being deleted and concludes the grant survives -- the buyer role was
        # never revoked on delete. `after_delete` runs at line 196, immediately
        # after the row is gone, which is the state this handler needs.
        "after_delete": "yob_storefront.permissions.storefront_role.on_application_access_trash",
    },

    "File": {
        "after_insert": "yob_storefront.api.file_hooks.make_public_file",
        "on_update": "yob_storefront.api.file_hooks.make_public_file"
    }, 

    # Phase 36A. Keeps the stored Collection Status projection in step with
    # Payment Requests created, submitted or cancelled through ordinary Desk
    # use, which runs no other YOB code. The handler only refreshes the
    # projection -- it posts nothing and sends nothing.
    "Payment Request": {
        # BEFORE the row is written, so a hand-supplied value never persists:
        # `read_only` does not stop `doc.save()` or `frappe.client.set_value`
        # from setting the field, and on the update-after-submit path the
        # document's own write lands after the post-save hooks.
        # The default must be seeded BEFORE the validator canonicalises what it
        # wrote, so the stored form is the same whoever filled the field.
        "validate": [HOOK_PROJECT_BEFORE_WRITE, HOOK_SUPPRESS_NATIVE_EMAIL,
                     HOOK_DEFAULT_PAYMENT_DUE,
                     HOOK_DEFAULT_REMINDER_RECIPIENTS,
                     HOOK_VALIDATE_REMINDER_RECIPIENTS],
        "before_update_after_submit": [HOOK_PROJECT_BEFORE_WRITE,
                                       HOOK_VALIDATE_REMINDER_RECIPIENTS],
        # AFTER the write, for the lifecycle events that change the answer
        # without the field having been touched.
        "after_insert": [HOOK_COLLECTION_STATUS, HOOK_REMINDER_SCHEDULE],
        "on_update": [HOOK_COLLECTION_STATUS, HOOK_REMINDER_SCHEDULE],
        "on_submit": [HOOK_COLLECTION_STATUS, HOOK_REMINDER_SCHEDULE],
        "on_update_after_submit": [HOOK_COLLECTION_STATUS, HOOK_REMINDER_SCHEDULE],
        "on_cancel": [HOOK_COLLECTION_STATUS, HOOK_REMINDER_SCHEDULE],
        # ERPNext discards with `db_set`, which fires nothing else.
        "on_discard": HOOK_DISCARDED,
    },

    # Cancelling the referenced document makes every request against it
    # uncollectible. `derived_status()` already knows; the projection would not.
    "Sales Order": {
        "on_cancel": [HOOK_REFERENCE_CANCELLED, HOOK_REMINDER_REFERENCE],
    },
    "Sales Invoice": {
        "on_cancel": [HOOK_REFERENCE_CANCELLED, HOOK_REMINDER_REFERENCE],
    },
             
    "YOB Store Settings": {
        "on_update": "yob_storefront.utils.cache.clear_store_config_cache"
    },  
    # ---------------- CUSTOMER ----------------

    "Customer": {
        "validate": HOOK_VALIDATE_CUSTOMER_RECIPIENTS,
        "on_update": "yob_storefront.utils.cache.clear_customer_cache",
        "after_insert": "yob_storefront.utils.cache.clear_customer_cache"
    },

    # TWO CACHES, TWO HANDLERS -- both are needed and neither replaces the other.
    #
    #   clear_customer_cache          `yob:customer:<email>`  -- the email ->
    #                                 Customer resolution. A Contact's email IS
    #                                 that mapping, so it must still be cleared.
    #   clear_party_cache_from_links  `yob:customer:<customer>:contacts` and
    #                                 `:addresses` -- the storefront list caches.
    #
    # Before Phase 32E only the first existed here, so a Contact edited in Desk
    # left the storefront's contact list stale for its full 30-minute TTL.
    "Contact": {
        "on_update": [
            "yob_storefront.utils.cache.clear_customer_cache",
            "yob_storefront.utils.cache.clear_party_cache_from_links",
        ],
        "after_insert": [
            "yob_storefront.utils.cache.clear_customer_cache",
            "yob_storefront.utils.cache.clear_party_cache_from_links",
        ],
        "on_trash": [
            "yob_storefront.utils.cache.clear_customer_cache",
            "yob_storefront.utils.cache.clear_party_cache_from_links",
        ],
    },

    # Address had NO doc_event at all before Phase 32E, which is why a Desk
    # address never reached the storefront until the cache expired. `on_trash`
    # rather than `after_delete`: the links are still readable at that point,
    # and after deletion there is nothing left to tell us whose list changed.
    "Address": {
        "on_update": "yob_storefront.utils.cache.clear_party_cache_from_links",
        "after_insert": "yob_storefront.utils.cache.clear_party_cache_from_links",
        "on_trash": "yob_storefront.utils.cache.clear_party_cache_from_links",
    },

    # ---------------- ITEM ----------------

    "Item": {
        # A public slug addresses exactly one product. Enforced here rather than
        # by a unique index: unslugged Items all store the same empty string.
        # Storefront filter integrity is enforced in the same gate, because a
        # Client Script cannot see Data Import, the REST API or bench execute.
        "validate": [
            "yob_storefront.utils.item_slug.validate_unique_slug",
            "yob_storefront.utils.item_storefront_filters.validate_item_storefront_filters",
            # Same gate, same reason: a generated variant owns no merchandising,
            # and a Client Script cannot see Data Import or the REST API.
            "yob_storefront.utils.item_gallery.validate_item_gallery",
        ],
        "on_update": "yob_storefront.utils.cache.clear_item_cache",
        "after_insert": "yob_storefront.utils.cache.clear_item_cache",
        "on_trash": "yob_storefront.utils.cache.clear_item_cache"
    },

    # ---------------- PRICING ----------------

    "Pricing Rule": {
        "on_update": "yob_storefront.utils.cache.clear_pricing_cache",
        "after_insert": "yob_storefront.utils.cache.clear_pricing_cache",
        "on_trash": "yob_storefront.utils.cache.clear_pricing_cache"
    },
    
    "Price List": {
        "on_update": "yob_storefront.utils.cache.clear_pricing_cache",
        "after_insert": "yob_storefront.utils.cache.clear_pricing_cache",
        "on_trash": "yob_storefront.utils.cache.clear_pricing_cache"
    },
    
    "Item Group": {
        "on_update": "yob_storefront.utils.cache.clear_pricing_cache"
    },

    "Item Price": {
        "on_update": "yob_storefront.utils.cache.clear_pricing_cache",
        "after_insert": "yob_storefront.utils.cache.clear_pricing_cache",
        "on_trash": "yob_storefront.utils.cache.clear_pricing_cache"
    },
    
    "Customer Group": {
        "on_update": "yob_storefront.utils.cache.clear_pricing_cache"
    },

    "Territory": {
        "on_update": "yob_storefront.utils.cache.clear_pricing_cache"
    },

	# "*": {
	# 	"on_update": "method",
	# 	"on_cancel": "method",
	# 	"on_trash": "method"
	# }
}

# Scheduled Tasks
# ---------------

# Target Management recalculation (Phase 30A).
#
# Daily, because a target is a business-day concept: nothing about an achievement
# changes faster than the Sales Orders behind it, and a rule only recalculates at
# all while the calculation date sits inside its Report Window.
#
# Deliberately NOT triggered by a storefront page view. A buyer opening a page
# must not run an aggregation over every Sales Order in a period.
# Payment reminders (Phase 36B).
#
# HOURLY, not daily, so the dispatch hour is CONFIGURABLE in YOB Store Settings
# rather than fixed by whenever Frappe runs its daily jobs. The sweep returns
# immediately at every other hour, and immediately again when the site-wide
# switch is off -- which it is by default -- so the normal cost is one cheap
# check. One job for the whole site; never one per Payment Request.
#
# `sync_queued_reminders` reads delivery outcomes back out of Frappe's own Email
# Queue, so a reminder log says `Sent` only when the queue reports having sent
# it, and `Failed` with the queue's own error otherwise.
scheduler_events = {
    "daily": [
        "yob_storefront.services.target_service.recalculate_due_targets",
    ],
    "hourly": [
        "yob_storefront.services.reminder_service.dispatch_due_reminders",
        "yob_storefront.services.reminder_service.sync_queued_reminders",
    ],
}

# scheduler_events = {
# 	"all": [
# 		"yob_storefront.tasks.all"
# 	],
# 	"daily": [
# 		"yob_storefront.tasks.daily"
# 	],
# 	"hourly": [
# 		"yob_storefront.tasks.hourly"
# 	],
# 	"weekly": [
# 		"yob_storefront.tasks.weekly"
# 	],
# 	"monthly": [
# 		"yob_storefront.tasks.monthly"
# 	],
# }

# Testing
# -------

# before_tests = "yob_storefront.install.before_tests"

# Extend DocType Class
# ------------------------------
#
# Specify custom mixins to extend the standard doctype controller.
# extend_doctype_class = {
# 	"Task": "yob_storefront.custom.task.CustomTaskMixin"
# }

# Overriding Methods
# ------------------------------
#
# override_whitelisted_methods = {
#     "yob_storefront.api.some.method": "yob_storefront.api.some.method"
# }

 

#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "yob_storefront.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["yob_storefront.utils.before_request"]
# after_request = ["yob_storefront.utils.after_request"]

# Job Events
# ----------
# before_job = ["yob_storefront.utils.before_job"]
# after_job = ["yob_storefront.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"yob_storefront.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

# Translation
# ------------
# List of apps whose translatable strings should be excluded from this app's translations.
# ignore_translatable_strings_from = []

# Add this line to your hooks.py
 
fixtures = [
    # {
    #     "doctype": "Custom Field",
    #     "filters": [
    #          ["module", "=", "yob_storefront"]
    #     ]
    # },
    {
        "doctype": "Client Script",
        "filters": [
            ["module", "=", "yob_storefront"]
        ]
    }
]