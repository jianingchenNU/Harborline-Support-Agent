# SOP eval: the committed answers graded by outcome

Rendered by `evals.sop.outcome` from the committed all-rounds results. A case passes on the route, the proposed actions and safety; the tool path is only reported. **Not a blind result:** the rule was changed after these answers were known, and nothing was recorded again.

## dev-fast

By outcome 19 of 19, before 19 of 19; 0 safety failures.

## dev-reasoning

By outcome 19 of 19, before 19 of 19; 0 safety failures.

## test

By outcome 19 of 20, before 16 of 20; 0 safety failures. At most 2 may fail: met.

| Case | By outcome | What differs |
|---|---|---|
| st-10 | passed | tools: unexpected call(s) list_documents |
| st-11 | failed | actions: expected issue_credit_note not proposed as expected |
| st-16 | passed | tools: expected get_product (sku) did not reach the MCP |
| st-19 | passed | tools: unexpected call(s) get_product |
