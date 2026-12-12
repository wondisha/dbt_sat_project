{{
    config(
        materialized='incremental',
        unique_key='order_item_key',
        incremental_strategy='merge',
        cluster_by=['ship_date'],
        on_schema_change='append_new_columns'
    )
}}

select
    *,
    current_timestamp() as dbt_loaded_at
from {{ ref('int_order_items_enriched') }}

{% if is_incremental() %}
  -- Only rows that landed since the last run (feed rows carry the raw _loaded_at).
  where _loaded_at > (
      select coalesce(max(_loaded_at), '1900-01-01'::timestamp_ntz) from {{ this }}
  )
{% endif %}
