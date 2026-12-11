# Runs inside `odoo shell` (stdin) as superuser; `env` is provided by Odoo. One-time/idempotent
# setup that JSON-2 cannot do (private ORM methods; erp-integration.md §8). Names verified
# against Odoo 19.0 source (researcher, 2026-12-11): res.users.group_ids, scope=None keys,
# base.group_user api_key_duration = 90 days.
# Prints exactly two machine-readable lines (HL_API_KEY=..., HL_API_KEY_EXPIRES=...); the host
# wrapper writes them to .secrets/ and never echoes the key.
import datetime

LOGIN = "svc_support_agent"
KEY_NAME = "harborline commerce-mcp"
CURRENCIES = ["USD", "EUR", "GBP", "AUD", "JPY", "BHD"]
GROUPS = [
    "base.group_user",
    "sales_team.group_sale_salesman_all_leads",
    "account.group_account_invoice",
]

company = env.company  # noqa: F821
usd = env.ref("base.USD")  # noqa: F821
if company.currency_id != usd:
    company.currency_id = usd
env["res.currency"].with_context(active_test=False).search(  # noqa: F821
    [("name", "in", CURRENCIES)]
).write({"active": True})

Users = env["res.users"].with_context(active_test=False)  # noqa: F821
user = Users.search([("login", "=", LOGIN)], limit=1)
group_ids = [env.ref(xmlid).id for xmlid in GROUPS]  # noqa: F821
if not user:
    user = Users.create(
        {"name": "Support Agent (integration)", "login": LOGIN, "group_ids": [(6, 0, group_ids)]}
    )
else:
    user.write({"active": True, "group_ids": [(6, 0, group_ids)]})

# Rotate: drop previous keys of this integration, issue a new one (max allowed by groups).
Keys = env["res.users.apikeys"].sudo()  # noqa: F821
Keys.search([("user_id", "=", user.id), ("name", "=", KEY_NAME)]).unlink()
days = max(user.all_group_ids.mapped("api_key_duration") or [0.0]) or 1.0
now = datetime.datetime.now(datetime.UTC).replace(microsecond=0, tzinfo=None)
expires = now + datetime.timedelta(days=days, hours=-1)
key = env["res.users.apikeys"].with_user(user)._generate(None, KEY_NAME, expires)  # noqa: F821
env.cr.commit()  # noqa: F821
print(f"HL_API_KEY={key}")
print(f"HL_API_KEY_EXPIRES={expires.isoformat()}+00:00")
