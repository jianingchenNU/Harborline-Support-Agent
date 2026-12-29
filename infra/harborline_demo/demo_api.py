"""Launch the interactive api after verifying the isolated demo settings."""


def main():
    import os
    import pathlib
    from urllib.parse import urlsplit

    import agent.llm.ledger as budget
    from common.config import get_settings

    s = get_settings()
    db = urlsplit(os.environ["DATABASE_URL"])
    if not (
        s.live_demo
        and s.runtime_live_models is False
        and db.hostname == "interactive-postgres"
        and db.port == 5432
        and db.username == "app_api"
        and db.path == "/harborline_demo"
        and s.erp_adapter == "fake"
        and s.model_mode == "live"
        and not s.public_demo
        and s.runtime_ledger_path == pathlib.Path("/srv/harborline/live/ledger.jsonl")
        and s.runtime_ledger_path.is_file()
        and s.budget_micro_usd_per_ticket == 2000000
        and budget.LIVE_DAY_MICRO_USD == 500000
    ):
        raise SystemExit(42)
    budget.LIVE_DAY_MICRO_USD = 10000000
    caps = budget.live_caps(s.budget_micro_usd_per_ticket)
    if not (
        caps.day_micro_usd == 10000000
        and caps.case_micro_usd == 2000000
        and caps.project_micro_usd == 20000000
        and caps.run_micro_usd == 20000000
        and caps.phase_cap(budget.CURRENT_PHASE) == 20000000
        and caps.input_tokens == 30000
    ):
        raise SystemExit(42)
    from datetime import UTC, datetime

    from api import live_demo

    if live_demo.LIVE_DAY_MICRO_USD != 10000000 or live_demo.ONE_CALL_MICRO_USD != 80480:
        raise SystemExit(42)
    status = live_demo.live_status(s.runtime_ledger_path, datetime.now(UTC))
    if not (
        status.on
        and status.spent is not None
        and status.limit.currency == "USD"
        and status.limit.amount_minor == 1000
        and status.resets_at is not None
    ):
        raise SystemExit(43)
    import uvicorn

    uvicorn.run("api.asgi:app", host="0.0.0.0", port=8000, access_log=False)  # noqa: S104 -- internal API on the isolated demo network.


if __name__ == "__main__":
    main()
