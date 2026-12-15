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
# The selling company (fictional): shown on Odoo documents; data/documents.py prints the same
# address on the seeded PDFs.
COMPANY_NAME = "Harborline Trading Co., Ltd."
COMPANY_STREET = "188 Jiangnan Road"
COMPANY_STREET2 = "Yinzhou District"
COMPANY_CITY = "Ningbo"
COMPANY_ZIP = "315100"
COMPANY_STATE_CODE = "浙"  # Zhejiang; Odoo 19 China states: GB/T 2260 code, Chinese name (浙江省)
COMPANY_COUNTRY_CODE = "CN"
GROUPS = [
    "base.group_user",
    "sales_team.group_sale_salesman_all_leads",
    "account.group_account_invoice",
]


def _find_one(env, model, domain, what):
    """Exactly one record or a clear failure (a silent miss once left the address empty)."""
    found = env[model].search(domain)
    if len(found) != 1:
        raise RuntimeError(f"bootstrap: expected exactly one {what}, found {len(found)}")
    return found[0]


company = env.company
usd = env.ref("base.USD")
if company.currency_id != usd:
    company.currency_id = usd
country = _find_one(env, "res.country", [("code", "=", COMPANY_COUNTRY_CODE)], "country CN")
state = _find_one(
    env,
    "res.country.state",
    [("code", "=", COMPANY_STATE_CODE), ("country_id", "=", country.id)],
    f"state {COMPANY_STATE_CODE} of CN",
)
company.write({"name": COMPANY_NAME, "email": "sales@harborline.example"})
company.partner_id.write(
    {
        "street": COMPANY_STREET,
        "street2": COMPANY_STREET2,
        "city": COMPANY_CITY,
        "zip": COMPANY_ZIP,
        "state_id": state.id,
        "country_id": country.id,
    }
)
env["res.currency"].with_context(active_test=False).search([("name", "in", CURRENCIES)]).write(
    {"active": True}
)

Users = env["res.users"].with_context(active_test=False)
user = Users.search([("login", "=", LOGIN)], limit=1)
group_ids = [env.ref(xmlid).id for xmlid in GROUPS]
if not user:
    user = Users.create(
        {"name": "Support Agent (integration)", "login": LOGIN, "group_ids": [(6, 0, group_ids)]}
    )
else:
    user.write({"active": True, "group_ids": [(6, 0, group_ids)]})

# Rotate: drop previous keys of this integration, issue a new one (max allowed by groups).
Keys = env["res.users.apikeys"].sudo()
Keys.search([("user_id", "=", user.id), ("name", "=", KEY_NAME)]).unlink()
days = max(user.all_group_ids.mapped("api_key_duration") or [0.0]) or 1.0
now = datetime.datetime.now(datetime.UTC).replace(microsecond=0, tzinfo=None)
expires = now + datetime.timedelta(days=days, hours=-1)
key = env["res.users.apikeys"].with_user(user)._generate(None, KEY_NAME, expires)
env.cr.commit()
print(f"HL_API_KEY={key}")
print(f"HL_API_KEY_EXPIRES={expires.isoformat()}+00:00")
