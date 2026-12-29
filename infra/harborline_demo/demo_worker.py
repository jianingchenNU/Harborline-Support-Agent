"""Launch the interactive worker after verifying the isolated demo settings."""


def main():
    import os
    import pathlib
    import runpy
    from urllib.parse import urlsplit

    try:
        os.environ["ANTHROPIC_API_KEY"] = pathlib.Path("/run/interactive/model").read_text("ascii")
    except OSError:
        raise SystemExit(41) from None
    import agent.llm.ledger as budget
    from agent.llm.ledger import CURRENT_PHASE, Ledger
    from agent.llm.prices import PriceTable
    from common.config import get_settings

    s = get_settings()
    db = urlsplit(os.environ["DATABASE_URL"])
    if not (
        s.live_demo
        and s.runtime_live_models is True
        and db.hostname == "interactive-postgres"
        and db.port == 5432
        and db.username == "app_worker"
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
    try:
        prices = PriceTable.load(s.price_table_path)
        if any(prices.get(model) is None for model in (s.model_fast, s.model_reasoning)):
            raise SystemExit(44)
    except Exception:
        raise SystemExit(44) from None
    try:
        import fcntl

        with s.runtime_ledger_path.open("rb") as ledger_lock:
            fcntl.flock(ledger_lock, fcntl.LOCK_SH)
            Ledger(
                s.runtime_ledger_path,
                prices,
                phase=CURRENT_PHASE,
                run_id="startup-read-only",
                caps=caps,
                baseline=[s.eval_ledger_path],
            ).project_total()
    except Exception:
        raise SystemExit(43) from None
    from datetime import timedelta

    import agent.send_policy as demo_policy

    demo_url = urlsplit(os.environ["DATABASE_URL"])
    if not (
        s.live_demo
        and s.runtime_live_models
        and s.database == "harborline_demo"
        and demo_url.hostname == "interactive-postgres"
        and demo_url.username == "app_worker"
        and demo_url.port == 5432
        and demo_url.path == "/harborline_demo"
        and s.smtp_host == "mailpit"
        and s.smtp_port == 1025
        and os.environ.get("SMTP_HOST") == "mailpit"
        and os.environ.get("SMTP_PORT") == "1025"
        and os.environ.get("ERP_ADAPTER") == "fake"
        and os.environ.get("MODEL_MODE") == "live"
        and timedelta(hours=24) == demo_policy.RATE_WINDOW
        and demo_policy.RATE_LIMIT == 3
    ):
        raise SystemExit(45)

    def demo_decision(n, **kwargs):
        return demo_policy.decide_send(
            demo_policy.SendFacts(autonomy="L1", draft_kind="reply", recent_replies=n, **kwargs)
        )

    if demo_decision(3).reason != "reply_rate_limited":
        raise SystemExit(46)
    demo_policy.RATE_LIMIT = 100
    if not (
        demo_decision(99).send
        and not demo_decision(100).send
        and demo_decision(100).reason == "reply_rate_limited"
        and not demo_decision(99, injection_suspected=True).send
        and not demo_decision(99, sender_verified=False).send
        and not demo_decision(99, recipient_verified=False).send
        and not demo_decision(99, human_latch=True).send
    ):
        raise SystemExit(47)
    runpy.run_path("/order_context.py", run_name="__main__")


if __name__ == "__main__":
    main()
