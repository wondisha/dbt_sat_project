with source as (
    select * from {{ source('feed', 'customer_updates') }}
)

select
    c_custkey                   as customer_key,
    c_acctbal::number(18, 2)    as account_balance,
    c_mktsegment                as market_segment,
    updated_at,
    _loaded_at
from source
