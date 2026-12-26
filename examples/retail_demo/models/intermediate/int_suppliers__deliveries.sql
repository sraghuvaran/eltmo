select
    po.purchase_order_id,
    po.supplier_id,
    po.product_id,
    po.quantity,
    {{ money('po.quantity * po.unit_cost') }} as order_cost,
    po.ordered_on,
    po.received_on,
    {{ days_between('po.ordered_on', 'po.received_on') }} as lead_days,
    s.promised_lead_days,
    case when po.received_on is null then null
         else {{ days_between('po.ordered_on', 'po.received_on') }} <= s.promised_lead_days end as on_time
from {{ ref('stg_purchase_orders') }} as po
join {{ ref('stg_suppliers') }} as s on po.supplier_id = s.supplier_id
