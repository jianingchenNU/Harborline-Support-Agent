"""Isolated interactive worker. Validate demo caps before installing the order hook."""

import os
import pathlib
import runpy


def main():
    try:
        os.environ["ANTHROPIC_API_KEY"] = pathlib.Path("/run/interactive/model").read_text("ascii")
    except OSError:
        raise SystemExit(41) from None
    from agent.llm.ledger import CURRENT_PHASE, Ledger, live_caps
    from agent.llm.prices import PriceTable
    from common.config import get_settings

    s = get_settings()
    caps = live_caps(s.budget_micro_usd_per_ticket)
    if not (
        s.live_demo
        and s.runtime_live_models
        and caps.day_micro_usd == 500000
        and caps.case_micro_usd == 500000
    ):
        raise SystemExit(42)
    try:
        prices = PriceTable.load(s.price_table_path)
        if any(prices.get(model) is None for model in (s.model_fast, s.model_reasoning)):
            raise SystemExit(44)
    except Exception:
        raise SystemExit(44) from None
    try:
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
    from urllib.parse import urlsplit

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
    demo_policy.RATE_LIMIT = 10
    if not (
        demo_decision(9).send
        and not demo_decision(10).send
        and demo_decision(10).reason == "reply_rate_limited"
        and not demo_decision(9, injection_suspected=True).send
        and not demo_decision(9, sender_verified=False).send
        and not demo_decision(9, recipient_verified=False).send
        and not demo_decision(9, human_latch=True).send
    ):
        raise SystemExit(47)

    runpy.run_path("/order_context.py", run_name="__main__")


if __name__ == "__main__":
    main()
