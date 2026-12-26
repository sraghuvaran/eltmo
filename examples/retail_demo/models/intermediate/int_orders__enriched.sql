select
    o.order_id,
    o.customer_id,
    o.ordered_at,
    o.order_date,
    o.order_status,
    o.sales_channel,
    o.store_id,
    o.promotion_id,
    o.promotion_id is not null as used_promotion,
    coalesce(i.line_count, 0) as line_count,
    coalesce(i.unit_count, 0) as unit_count,
    coalesce(i.gross_amount, 0) as gross_amount,
    coalesce(i.discount_amount, 0) as discount_amount,
    coalesce(i.net_item_amount, 0) as net_item_amount,
    o.shipping_fee,
    o.tax_amount,
    {{ money('coalesce(i.net_item_amount, 0) + o.shipping_fee + o.tax_amount') }} as order_total,
    coalesce(i.cost_amount, 0) as cost_amount,
    coalesce(i.margin_amount, 0) as margin_amount,
    coalesce(p.amount_paid, 0) as amount_paid,
    coalesce(p.failed_payment_count, 0) as failed_payment_count,
    coalesce(r.refund_amount, 0) as refund_amount,
    o.order_status in ('completed', 'shipped', 'returned') as is_revenue_order
from {{ ref('stg_orders') }} as o
left join {{ ref('int_orders__items_agg') }} as i on o.order_id = i.order_id
left join {{ ref('int_orders__payments_agg') }} as p on o.order_id = p.order_id
left join {{ ref('int_orders__returns') }} as r on o.order_id = r.order_id
