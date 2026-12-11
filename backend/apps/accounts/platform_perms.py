"""Who on the platform team may do what.

Every platform administrator has a role. The role is a fixed list of permissions, and every platform endpoint is matched against RULES
below in one place (the permission class ``IsPlatformAdmin`` calls ``allowed``), so a new endpoint is never accidentally open to every role:
anything not listed needs the ``platform.other`` permission, which only the Super and Platform administrators hold.
"""
SUPER, PLATFORM, SUPPORT, FINANCE = "super_admin", "platform_admin", "support_admin", "finance_admin"
LABELS = {SUPER: "Super Administrator", PLATFORM: "Platform Administrator", SUPPORT: "Support Administrator", FINANCE: "Finance Administrator"}
ROLE_CHOICES = [(k, v) for k, v in LABELS.items()]

ROLES = {
    SUPER: {"*"},
    PLATFORM: {"companies.view", "companies.manage", "plans.view", "plans.manage", "billing.view", "billing.manage", "finance.view", "audit.view", "settings.view",
               "settings.manage", "platform.other", "data.view"},
    SUPPORT: {"companies.view", "plans.view", "billing.view", "audit.view", "settings.view"},
    FINANCE: {"companies.view", "plans.view", "billing.view", "finance.view", "finance.withdraw", "audit.view"},
}

READ = {"GET", "HEAD", "OPTIONS"}
ANY = None
# (path prefix after /api/v1/, methods, permission): the first match wins
RULES = [
    ("platform/admins", ANY, "admins.manage"),
    ("platform/data", READ, "data.view"), ("platform/data", ANY, "data.manage"),
    ("platform/restaurants", READ, "companies.view"), ("platform/restaurants", ANY, "companies.manage"),
    ("platform/plans", READ, "plans.view"), ("platform/plans", ANY, "plans.manage"),
    ("billing/platform/plans", READ, "plans.view"), ("billing/platform/plans", ANY, "plans.manage"),
    ("billing/platform/analytics", ANY, "finance.view"),
    ("billing/platform", READ, "billing.view"), ("billing/platform", ANY, "billing.manage"),
    ("payments/platform/withdrawals", READ, "finance.view"), ("payments/platform/withdrawals", ANY, "finance.withdraw"),
    ("platform/audit-logs", ANY, "audit.view"),
    ("platform/dashboard", ANY, "companies.view"),
    ("platform/settings", READ, "settings.view"), ("platform/settings", ANY, "settings.manage"),
]


def perms_of(user) -> set:
    return ROLES.get(getattr(user, "platform_role", SUPER) or SUPER, set())


def has(user, perm: str) -> bool:
    p = perms_of(user)
    return "*" in p or perm in p


def required(path: str, method: str) -> str:
    path = path.removeprefix("/api/v1/").lstrip("/")
    if path.startswith("platform/restaurants/") and path.rstrip("/").endswith("/purge"):
        return "companies.purge"
    for prefix, methods, perm in RULES:
        if (path == prefix or path.startswith(prefix + "/")) and (methods is None or method in methods):
            return perm
    return "platform.other"


def allowed(user, path: str, method: str) -> bool:
    return has(user, required(path, method))
