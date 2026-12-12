-- Line items joined to their order, customer geography, and computed amounts.
-- Ephemeral: compiled inline into downstream marts.
with line_items as (
    select * from {{ ref('int_line_items') }}
),

orders as (
    select * from {{ ref('int_orders') }}
),

customers as (
    select * from {{ ref('int_customers') }}
),

nations as (
    select * from {{ ref('stg_tpch__nations') }}
),

regions as (
    select * from {{ ref('stg_tpch__regions') }}
)

select
    li.order_item_key,
    li.order_key,
    li.line_number,
    li.part_key,
    li.supplier_key,
    o.customer_key,
    o.order_date,
    o.order_status,
    li.ship_date,
    li.commit_date,
    li.receipt_date,
    li.ship_mode,
    li.return_flag,
    li.line_status,
    n.nation_name                                                   as customer_nation,
    r.region_name                                                   as customer_region,
    li.quantity,
    li.extended_price                                               as gross_amount,
    round(li.extended_price * li.discount_pct, 2)                   as discount_amount,
    round(li.extended_price * (1 - li.discount_pct), 2)             as net_amount,
    round(li.extended_price * (1 - li.discount_pct) * li.tax_pct, 2) as tax_amount,
    round(li.extended_price * (1 - li.discount_pct) * (1 + li.tax_pct), 2) as net_amount_with_tax,
    li.receipt_date > li.commit_date                                as is_late_delivery,
    li._loaded_at
from line_items li
inner join orders o     on li.order_key = o.order_key
inner join customers c  on o.customer_key = c.customer_key
inner join nations n    on c.nation_key = n.nation_key
inner join regions r    on n.region_key = r.region_key
