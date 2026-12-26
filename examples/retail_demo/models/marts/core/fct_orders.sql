select
    order_id,
    customer_id,
    ordered_at,
    order_date,
    order_status,
    sales_channel,
    store_id,
    used_promotion,
    cast(line_count as integer) as line_count,
    cast(unit_count as integer) as unit_count,
    {{ money('gross_amount') }} as gross_amount,
    {{ money('discount_amount') }} as discount_amount,
    {{ money('net_item_amount') }} as net_revenue,
    order_total,
    {{ money('margin_amount') }} as margin_amount,
    {{ money('refund_amount') }} as refund_amount,
    is_revenue_order
from {{ ref('int_orders__enriched') }}
