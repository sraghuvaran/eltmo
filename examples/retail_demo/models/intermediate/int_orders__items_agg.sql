select
    order_id,
    count(*) as line_count,
    sum(quantity) as unit_count,
    sum(gross_amount) as gross_amount,
    sum(discount_amount) as discount_amount,
    sum(net_amount) as net_item_amount,
    sum(cost_amount) as cost_amount,
    sum(margin_amount) as margin_amount
from {{ ref('int_order_items__priced') }}
group by order_id
