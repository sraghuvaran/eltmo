select
    promotion_id,
    promo_code,
    discount_type,
    discount_value,
    starts_on,
    ends_on,
    orders_using_promo,
    total_discount,
    promo_revenue,
    round({{ safe_divide('promo_revenue', 'total_discount') }}, 2) as revenue_per_discount_dollar
from {{ ref('int_promotions__usage') }}
