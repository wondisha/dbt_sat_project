with source as (
    select * from {{ source('feed', 'lineitems') }}
)

select
    {{ dbt_utils.generate_surrogate_key(['l_orderkey', 'l_linenumber']) }} as order_item_key,
    l_orderkey                          as order_key,
    l_partkey                           as part_key,
    l_suppkey                           as supplier_key,
    l_linenumber                        as line_number,
    l_quantity::number(18, 2)           as quantity,
    l_extendedprice::number(18, 2)      as extended_price,
    l_discount::number(5, 4)            as discount_pct,
    l_tax::number(5, 4)                 as tax_pct,
    l_returnflag                        as return_flag,
    l_linestatus                        as line_status,
    l_shipdate                          as ship_date,
    l_commitdate                        as commit_date,
    l_receiptdate                       as receipt_date,
    l_shipinstruct                      as ship_instructions,
    l_shipmode                          as ship_mode,
    _loaded_at
from source
