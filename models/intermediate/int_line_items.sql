{{ config(materialized='view') }}

{% set cols %}
    order_item_key, order_key, part_key, supplier_key, line_number, quantity,
    extended_price, discount_pct, tax_pct, return_flag, line_status, ship_date,
    commit_date, receipt_date, ship_instructions, ship_mode
{% endset %}

select {{ cols }}, '1900-01-01'::timestamp_ntz as _loaded_at
from {{ ref('stg_tpch__lineitem') }}

union all

select {{ cols }}, _loaded_at
from {{ ref('stg_feed__lineitem') }}
