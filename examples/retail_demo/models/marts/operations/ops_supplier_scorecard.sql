select
    s.supplier_id,
    s.supplier_name,
    s.promised_lead_days,
    count(d.purchase_order_id) as purchase_orders,
    round(avg(d.lead_days), 1) as avg_lead_days,
    {{ pct('sum(case when d.on_time then 1 else 0 end)', 'count(d.received_on)') }} as on_time_pct,
    sum(d.order_cost) as total_spend,
    s.quality_score
from {{ ref('dim_suppliers') }} as s
left join {{ ref('int_suppliers__deliveries') }} as d on s.supplier_id = d.supplier_id
group by s.supplier_id, s.supplier_name, s.promised_lead_days, s.quality_score
