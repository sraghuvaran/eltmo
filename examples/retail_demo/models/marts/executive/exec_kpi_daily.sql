with sessions as (
    select session_date, count(*) as sessions, sum(case when converted then 1 else 0 end) as conversions
    from {{ ref('fct_sessions') }}
    group by 1
),

spend as (
    select spend_date, sum(cost) as ad_spend
    from {{ ref('int_marketing__spend_daily') }}
    group by 1
)

select
    r.date_day,
    r.order_count,
    r.net_revenue,
    r.gross_margin,
    coalesce(s.sessions, 0) as sessions,
    {{ pct('s.conversions', 's.sessions') }} as conversion_rate_pct,
    coalesce(sp.ad_spend, 0) as ad_spend
from {{ ref('fin_daily_revenue') }} as r
left join sessions as s on r.date_day = s.session_date
left join spend as sp on r.date_day = sp.spend_date
