"""
The single source of truth for every permission in the system.

Roles (rows in the database) are bundles of these codenames. Code checks
codenames, never role names: `can(user, "payroll.manage")`, not
`user.role == "owner"`. That way a role can be renamed, split or customised
without touching any business code.
"""

PERMISSIONS = {
    # organization
    "org.manage": "Manage organization and branches",
    "users.manage": "Create users and assign roles",
    "payment.policy.manage": "Set branch payment policy",
    # catalog and recipes
    "menu.edit": "Edit menu and prices",
    "recipe.edit": "Edit recipes",
    "cost.view": "View costs and profit",
    "recipe.view": "View recipes",
    "order.view": "View orders and the kitchen queue",
    # orders and kitchen
    "order.create": "Create and edit orders",
    "kitchen.update": "Update kitchen tickets",
    "payment.take": "Take payments and run the cash drawer",
    "void.request": "Request a void or discount",
    "void.approve": "Approve voids and discounts",
    "payment.view": "View payments and drawer sessions",
    # stock and purchasing
    "stock.receive": "Receive stock and record purchases",
    "waste.record": "Record waste",
    "waste.approve": "Approve waste and stock adjustments",
    "stock.count": "Run stock counts",
    "supplier.manage": "Manage suppliers and purchase orders",
    "purchase.draft": "Draft purchase orders",
    "ingredient.manage": "Create and edit ingredient definitions",
    "stock.view": "View stock levels and the stock ledger",
    "supplier.view": "View suppliers and their price lists",
    # intelligence and oversight
    "analytics.view": "View analytics dashboards",
    "audit.view": "View the audit log",
    # staff and payroll
    "timesheet.approve": "Approve timesheets",
    "payroll.manage": "Set pay rates and run payroll",
    "payroll.view": "View pay rates and payroll detail",
    "payslip.view_own": "View own hours and payslips",
    "time.clock": "Clock in and out",
    "time.view": "View staff hours",
    "time.manage": "Correct staff hours",
    "payroll.approve": "Approve a payroll run"
}
