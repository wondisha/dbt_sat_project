{{ config(materialized='view') }}

-- Historical TPC-H orders + new orders from the feed.
-- Historical rows get a fixed _loaded_at so incremental models treat them as "old".
select
    order_key, customer_key, order_status_code, order_status, total_price,
    order_date, order_priority, clerk, ship_priority,
    '1900-01-01'::timestamp_ntz as _loaded_at
from {{ ref('stg_tpch__orders') }}

union all

select
    order_key, customer_key, order_status_code, order_status, total_price,
    order_date, order_priority, clerk, ship_priority,
    _loaded_at
from {{ ref('stg_feed__orders') }}
