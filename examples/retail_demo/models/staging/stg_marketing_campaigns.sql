select
    cast(campaign_id as integer) as campaign_id,
    campaign_name,
    channel as marketing_channel,
    cast(starts_on as date) as starts_on,
    cast(ends_on as date) as ends_on,
    {{ money('budget') }} as budget
from {{ source('marketing', 'raw_marketing_campaigns') }}
