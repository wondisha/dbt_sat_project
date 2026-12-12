with customers as (
    select * from {{ ref('int_customers') }}
),

nations as (
    select * from {{ ref('stg_tpch__nations') }}
),

regions as (
    select * from {{ ref('stg_tpch__regions') }}
),

order_stats as (
    select
        customer_key,
        min(order_date)             as first_order_date,
        max(order_date)             as last_order_date,
        count(*)                    as lifetime_orders,
        sum(net_amount_with_tax)    as lifetime_value
    from {{ ref('fct_orders') }}
    group by customer_key
)

select
    c.customer_key,
    c.customer_name,
    c.market_segment,
    c.account_balance,
    c.last_updated_at,
    n.nation_name,
    r.region_name,
    s.first_order_date,
    s.last_order_date,
    coalesce(s.lifetime_orders, 0)  as lifetime_orders,
    coalesce(s.lifetime_value, 0)   as lifetime_value,
    case
        when s.lifetime_orders is null  then 'never_ordered'
        when s.lifetime_value >= 1000000 then 'high_value'
        when s.lifetime_value >= 250000  then 'mid_value'
        else 'low_value'
    end                             as value_tier
from customers c
inner join nations n on c.nation_key = n.nation_key
inner join regions r on n.region_key = r.region_key
left join order_stats s on c.customer_key = s.customer_key
