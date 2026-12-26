select
    c.customer_id,
    c.full_name,
    c.email,
    c.signup_date,
    c.acquisition_channel,
    c.is_marketing_opt_in,
    a.city,
    a.region,
    a.country_code,
    h.first_order_date,
    h.last_order_date,
    cast(coalesce(h.revenue_order_count, 0) as integer) as order_count,
    {{ money('coalesce(h.lifetime_revenue, 0)') }} as lifetime_revenue,
    {{ money('coalesce(h.lifetime_margin, 0)') }} as lifetime_margin,
    case
        when h.revenue_order_count is null or h.revenue_order_count = 0 then 'prospect'
        when h.revenue_order_count = 1 then 'new'
        when h.revenue_order_count < 4 then 'repeat'
        else 'loyal'
    end as customer_tier
from {{ ref('stg_customers') }} as c
left join {{ ref('int_customers__current_address') }} as a on c.customer_id = a.customer_id
left join {{ ref('int_customers__order_history') }} as h on c.customer_id = h.customer_id
