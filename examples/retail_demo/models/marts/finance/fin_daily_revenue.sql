select
    d.date_day,
    count(o.order_id) as order_count,
    {{ money('coalesce(sum(o.net_revenue), 0)') }} as net_revenue,
    {{ money('coalesce(sum(o.margin_amount), 0)') }} as gross_margin,
    {{ money('coalesce(sum(o.refund_amount), 0)') }} as refunds
from {{ ref('dim_date') }} as d
left join {{ ref('fct_orders') }} as o on d.date_day = o.order_date and o.is_revenue_order
where d.date_day between date '2025-01-01' and date '2026-11-30'
group by d.date_day
