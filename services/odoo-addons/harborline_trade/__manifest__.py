{
    "name": "Harborline Trade",
    "summary": "Export fields, claims, trade documents and version tokens for the support agent",
    "description": "Harborline Support Agent addon (contracts/erp-integration.md §3).",
    "version": "19.0.1.0.0",
    "license": "LGPL-3",
    "author": "Harborline",
    "category": "Sales",
    "depends": ["sale_management", "sale_stock", "account", "contacts"],
    "data": [
        "security/ir.model.access.csv",
        "data/ir_sequence_data.xml",
    ],
    "installable": True,
    "application": False,
}
