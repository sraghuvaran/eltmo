select
    cast(rate_date as date) as rate_date,
    currency,
    cast(usd_rate as numeric(10, 4)) as usd_rate
from {{ source('finance', 'raw_exchange_rates') }}
