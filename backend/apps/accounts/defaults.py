"""
Default roles, copied from the permission matrix in the design document.

These are only a starting point: after seeding, an owner can add or remove
permissions on any role. Scope (organization-wide vs one branch) is decided
when a role is ASSIGNED, not here; the usual pattern is:
  Owner, Chain Manager, Auditor  -> assigned organization-wide
  everyone else                  -> assigned to a specific branch
"""
from .catalog import PERMISSIONS

DEFAULT_ROLES = {
    "Owner": {
        "description": "Full control of the organization.",
        "permissions": sorted(PERMISSIONS),
    },
    "Chain Manager": {
        "description": "Runs all branches; no organization settings.",
        "permissions": [
            "users.manage", "payment.policy.manage", "menu.edit", "recipe.edit",
            "cost.view", "order.create", "void.approve", "stock.receive",
            "waste.approve", "stock.count", "supplier.manage", "analytics.view",
            "audit.view", "timesheet.approve", "payroll.manage", "payroll.view",
            "payslip.view_own", "stock.view", "ingredient.manage", "recipe.view", "order.view", "payment.view",
            "supplier.view", "purchase.draft", "time.clock", "time.view", "time.manage"
        ],
    },
    "Branch Manager": {
        "description": "Runs one branch. Cannot edit recipes or see individual pay.",
        "permissions": [
            "users.manage", "cost.view", "order.create", "kitchen.update",
            "payment.take", "void.approve", "stock.receive", "waste.record",
            "waste.approve", "stock.count", "supplier.manage", "analytics.view",
            "audit.view", "timesheet.approve", "payslip.view_own", "stock.view",
            "recipe.view", "order.view", "payment.view", "supplier.view", "purchase.draft",
            "time.clock", "time.view", "time.manage"
        ],
    },
    "Waiter": {
        "description": "Takes and serves orders.",
        "permissions": ["order.create", "void.request", "waste.record", "payslip.view_own", "order.view",
                        "time.clock",],
    },
    "Chef": {
        "description": "Works the kitchen display. Cannot change recipes.",
        "permissions": ["kitchen.update", "waste.record", "payslip.view_own", "stock.view", "order.view",
                        "time.clock", "recipe.view"],
    },
    "Cashier": {
        "description": "Takes payments and runs the cash drawer.",
        "permissions": ["order.create", "payment.take", "void.request", "payslip.view_own", "order.view"],
    },
    "Storekeeper": {
        "description": "Receives deliveries, counts stock, drafts purchase orders.",
        "permissions": [
            "stock.receive", "waste.record", "stock.count", "purchase.draft",
            "payslip.view_own", "stock.view", "supplier.view"
        ],
    },
    "Auditor": {
        "description": "Read-only oversight.",
        "permissions": ["cost.view", "analytics.view", "audit.view", "payroll.view", "stock.view", "recipe.view",
                        "order.view", "payment.view", "supplier.view", "time.view"],
    },
}
