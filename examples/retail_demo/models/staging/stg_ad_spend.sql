select
    cast(spend_id as integer) as spend_id,
    cast(campaign_id as integer) as campaign_id,
    cast(spend_date as date) as spend_date,
    cast(impressions as integer) as impressions,
    cast(clicks as integer) as clicks,
    {{ money('cost') }} as cost
from {{ source('marketing', 'raw_ad_spend') }}
