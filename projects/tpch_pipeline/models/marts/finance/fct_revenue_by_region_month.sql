select
    customer_region                         as region_name,
    customer_nation                         as nation_name,
    date_trunc('month', order_date)::date   as order_month,
    count(distinct order_key)               as order_count,
    count(*)                                as item_count,
    sum(quantity)                           as total_quantity,
    sum(gross_amount)                       as gross_revenue,
    sum(discount_amount)                    as discounts,
    sum(net_amount)                         as net_revenue,
    sum(net_amount_with_tax)                as net_revenue_with_tax,
    sum(iff(return_flag = 'R', net_amount, 0)) as returned_revenue
from {{ ref('fct_order_items') }}
group by 1, 2, 3
