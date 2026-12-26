select
    p.promotion_id,
    p.promo_code,
    p.discount_type,
    p.discount_value,
    p.starts_on,
    p.ends_on,
    count(o.order_id) as orders_using_promo,
    coalesce(sum(o.discount_amount), 0) as total_discount,
    coalesce(sum(o.net_item_amount), 0) as promo_revenue
from {{ ref('stg_promotions') }} as p
left join {{ ref('int_orders__enriched') }} as o on p.promotion_id = o.promotion_id and o.is_revenue_order
group by p.promotion_id, p.promo_code, p.discount_type, p.discount_value, p.starts_on, p.ends_on
