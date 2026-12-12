with orders as (
    select * from {{ ref('int_orders') }}
),

items as (
    select
        order_key,
        any_value(customer_nation)      as customer_nation,
        any_value(customer_region)      as customer_region,
        count(*)                        as item_count,
        sum(quantity)                   as total_quantity,
        sum(gross_amount)               as gross_amount,
        sum(discount_amount)            as discount_amount,
        sum(net_amount)                 as net_amount,
        sum(tax_amount)                 as tax_amount,
        sum(net_amount_with_tax)        as net_amount_with_tax,
        count_if(is_late_delivery)      as late_item_count,
        max(receipt_date)               as last_receipt_date
    from {{ ref('fct_order_items') }}
    group by order_key
)

select
    o.order_key,
    o.customer_key,
    o.order_date,
    o.order_status,
    o.order_priority,
    i.customer_nation,
    i.customer_region,
    i.item_count,
    i.total_quantity,
    i.gross_amount,
    i.discount_amount,
    i.net_amount,
    i.tax_amount,
    i.net_amount_with_tax,
    o.total_price                       as source_total_price,
    i.late_item_count,
    i.late_item_count > 0               as has_late_items,
    datediff('day', o.order_date, i.last_receipt_date) as days_to_complete
from orders o
inner join items i on o.order_key = i.order_key
