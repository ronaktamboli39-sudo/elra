# Approval package AP-sig-be32b9ec42

**Approval status: pending_human_approval**

## Summary
- **What broke:** Change chg_7f05da9a renamed the payload field from currency to currency_code in the mobile checkout serializer, leaving currency null in table:raw.orders and causing pipeline:transform_staging_orders to drop those orders. (table:raw.orders, severity high)
- **Why:** Insufficient grounded evidence to explain why.
- **What to change (proposed, NOT applied):** Update services/mobile_checkout/serializer.py to emit both 'currency' and 'currency_code' in the serialized payload to maintain backward compatibility with downstream ingestion and staging pipelines. Backfill NULL currency values in raw.orders using currency_code and re-trigger pipeline:transform_staging_orders and downstream reporting models.
- **Confidence:** 95% (diagnosed)

<details><summary>Full detail and evidence</summary>

Symptom: [severity 0.68] table:analytics.channel_funnel conversion dropped to 0.06754 (expected about 0.12536) on 2026-03-09. Related: table:analytics.category_sales revenue_usd[category=beauty] dropped to 1144.01 (expected about 2280.46) on 2026-03-09; table:analytics.channel_funnel conversion[channel=direct] dropped to 0.01757 (expected about 0.03485) on 2026-03-09; table:analytics.category_sales units[category=beauty] dropped to 45 (expected about 89) on 2026-03-09; table:analytics.channel_funnel orders[channel=direct] dropped to 35 (expected about 69) on 2026-03-09; table:analytics.channel_funnel conversion[channel=email] dropped to 0.02139 (expected about 0.0417) on 2026-03-09; table:analytics.daily_revenue revenue_usd[country=GB] dropped to 4982.07 (expected about 9462.79) on 2026-03-10

Fix type: code; target: services/mobile_checkout/serializer.py (seen in evidence)

PROPOSED PATCH, NOT APPLIED
```
--- a/services/mobile_checkout/serializer.py
+++ b/services/mobile_checkout/serializer.py
@@ -8,5 +8,6 @@
         "order_ts": order.created_at,
         "status": order.status,
+        "currency": order.currency,
         "currency_code": order.currency,
         "country": order.country,
         "total_amount": order.total,
```

## Incident
- status: diagnosed
- what: Change chg_7f05da9a renamed the payload field from currency to currency_code in the mobile checkout serializer, leaving currency null in table:raw.orders and causing pipeline:transform_staging_orders to drop those orders.
- where: table:raw.orders
- why: Insufficient grounded evidence to explain why.
- category: schema_change
- confidence: 0.95
- severity: high
- severity_reason: 46% deviation; 6 downstream table(s) exposed

## Causal chain
1. Change chg_7f05da9a renamed the payload field from currency to currency_code in the mobile checkout serializer, leaving currency null in table:raw.orders and causing pipeline:transform_staging_orders to drop those orders. [E1, E2, E3, E4, E8, E11, E13]

## Cited evidence
- E1 `upstream_health`: UPSTREAM ANOMALIES: job transform_staging_orders keeps 52% of rows (usually 92%) since 2026-03-08; table:raw.orders.currency empty in 44% of rows (usually 0%) since 2026-03-08. Measured shifts: table:analytics.channel_funnel conversion dropped to 0.06754 (expected about 0.12536) on 2026-03-09; table:analytics.channel_funnel orders dropped to 197 (expected about 346) on 2026-03-09; table:analytics.channel_funnel conversion[channel=direct] dropped to 0.01757 (expected about 0.03485) on 2026-03-09;...(truncated)
- E2 `get_lineage`: 32 lineage edges
- E3 `list_changes`: 4 changes
- E4 `pipeline_runs`: 36 runs, 0 failed
- E8 `get_diff`: diff of chg_7f05da9a
- E11 `get_schema`: table:raw.orders has 11 columns
- E13 `table_profile`: table:raw.orders: 8 periods

## Proposed remediation (not applied)
Update services/mobile_checkout/serializer.py to emit both 'currency' and 'currency_code' in the serialized payload to maintain backward compatibility with downstream ingestion and staging pipelines. Backfill NULL currency values in raw.orders using currency_code and re-trigger pipeline:transform_staging_orders and downstream reporting models.

**Impact:** Restores missing currency values for mobile checkout orders in raw.orders and ensures transform_staging_orders processes all valid orders, restoring accurate metrics across analytics.channel_funnel and daily revenue tables.

## Risks
- Slight increase in payload size by including both currency and currency_code fields.
- Re-running downstream pipelines could cause temporary read/write contention or delayed execution during backfill.

## Validation
- Deploy the updated serializer to staging and verify mobile order payloads contain both currency and currency_code.
- Execute data correction on table:raw.orders: UPDATE raw.orders SET currency = currency_code WHERE currency IS NULL AND currency_code IS NOT NULL.
- Re-run pipeline:transform_staging_orders and downstream pipelines (transform_staging_order_items, build_channel_funnel, build_daily_revenue).
- Run validation SQL queries to ensure zero nulls in raw.orders.currency and that staging retention rates return to expected baseline (~92%).

## Rollback
- Revert changes to services/mobile_checkout/serializer.py via git revert.
- If raw.orders update causes issues, restore currency values from backup or point-in-time snapshot.

## Change risk
low

## Alternative
Update pipeline:transform_staging_orders to read COALESCE(currency, currency_code) instead of modifying serializer.py, though this leaves raw.orders.currency partially populated and requires downstream logic alterations.

## Affected downstream assets
- pipeline:build_category_sales
- pipeline:build_channel_funnel
- pipeline:build_daily_revenue
- pipeline:build_payment_reconciliation
- pipeline:transform_staging_order_items
- pipeline:transform_staging_orders
- table:analytics.category_sales
- table:analytics.channel_funnel
- table:analytics.daily_revenue
- table:analytics.payment_reconciliation
- table:staging.order_items
- table:staging.orders

## Validation queries (read-only, checked)
```sql
SELECT COUNT(*) FROM raw.orders WHERE currency IS NULL AND currency_code IS NOT NULL;
```
Expected after fix: 0
Current result: [{"count_star()": 577}]
```sql
SELECT COUNT(*) FROM raw.orders WHERE currency IS NULL AND ingested_at >= '2026-03-08';
```
Expected after fix: 0
Current result: [{"count_star()": 577}]

## History (revision 1)

## Missing information
- 2 model call(s) failed, so this result may be incomplete: LLMRateLimitedError: gave up after 8 attempts: 503 UNAVAILABLE. {'error': {'code': 503, 'message': 'This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later.', 'status': 'UNAVAILABLE'}}

## Human decision
Pending. Approve, reject or send back.

</details>
