{# SCD Type 2 history of customers. Each hourly feed batch changes account
   balance / segment for ~50 customers; every change becomes a new version
   here (dbt_valid_from / dbt_valid_to). #}
{% snapshot customers_snapshot %}
{{
    config(
        unique_key='customer_key',
        strategy='check',
        check_cols=['customer_name', 'address', 'phone', 'account_balance', 'market_segment']
    )
}}
select * exclude (last_updated_at) from {{ ref('int_customers') }}
{% endsnapshot %}
