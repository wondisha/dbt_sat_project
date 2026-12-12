{{ config(materialized='view') }}

-- Current state of each customer: TPC-H base record with the latest feed update applied.
with base as (
    select * from {{ ref('stg_tpch__customers') }}
),

latest_update as (
    select *
    from {{ ref('stg_feed__customer_updates') }}
    qualify row_number() over (
        partition by customer_key order by updated_at desc, _loaded_at desc
    ) = 1
)

select
    b.customer_key,
    b.customer_name,
    b.address,
    b.nation_key,
    b.phone,
    coalesce(u.account_balance, b.account_balance)  as account_balance,
    coalesce(u.market_segment, b.market_segment)    as market_segment,
    u.updated_at                                    as last_updated_at
from base b
left join latest_update u on b.customer_key = u.customer_key
