with demand as (
    select product_id, sum(units_sold) / 90.0 as avg_daily_units
    from {{ ref('int_products__sales_daily') }}
    where order_date > date '2026-09-01'
    group by product_id
)

select
    h.product_id,
    h.product_name,
    h.units_on_hand,
    round(cast(d.avg_daily_units as numeric), 2) as avg_daily_units,
    round({{ safe_divide('h.units_on_hand', 'd.avg_daily_units') }}, 1) as days_of_cover,
    case
        when {{ safe_divide('h.units_on_hand', 'd.avg_daily_units') }} < 14 then 'high'
        when {{ safe_divide('h.units_on_hand', 'd.avg_daily_units') }} < 30 then 'medium'
        else 'low'
    end as stockout_risk
from {{ ref('ops_inventory_health') }} as h
left join demand as d on h.product_id = d.product_id
