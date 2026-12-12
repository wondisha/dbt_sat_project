with source as (
    select * from {{ source('tpch', 'customer') }}
)

select
    c_custkey                   as customer_key,
    c_name                      as customer_name,
    c_address                   as address,
    c_nationkey                 as nation_key,
    c_phone                     as phone,
    c_acctbal::number(18, 2)    as account_balance,
    c_mktsegment                as market_segment
from source
