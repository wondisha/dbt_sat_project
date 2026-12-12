with source as (
    select * from {{ source('feed', 'orders') }}
)

select
    o_orderkey                      as order_key,
    o_custkey                       as customer_key,
    o_orderstatus                   as order_status_code,
    case o_orderstatus
        when 'F' then 'fulfilled'
        when 'O' then 'open'
        when 'P' then 'partial'
    end                             as order_status,
    o_totalprice::number(18, 2)     as total_price,
    o_orderdate                     as order_date,
    o_orderpriority                 as order_priority,
    o_clerk                         as clerk,
    o_shippriority                  as ship_priority,
    _loaded_at
from source
