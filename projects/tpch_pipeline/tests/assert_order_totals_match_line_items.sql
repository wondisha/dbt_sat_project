-- Reconciliation: the order total in the source system must equal the sum of
-- its line items (net of discount, plus tax), within a small rounding tolerance.
-- Returns failing rows; test passes when zero rows are returned.
select
    order_key,
    source_total_price,
    net_amount_with_tax,
    abs(source_total_price - net_amount_with_tax) as difference
from {{ ref('fct_orders') }}
where abs(source_total_price - net_amount_with_tax) > 1.00
