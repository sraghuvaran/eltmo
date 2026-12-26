select
    cast(promotion_id as integer) as promotion_id,
    promo_code,
    discount_type,
    cast(discount_value as integer) as discount_value,
    cast(starts_on as date) as starts_on,
    cast(ends_on as date) as ends_on
from {{ source('marketing', 'raw_promotions') }}
