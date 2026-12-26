{{ config(materialized='table') }}

{% if target.type == 'postgres' %}
select cast(d as date) as date_day
from generate_series(date '2025-01-01', date '2027-01-01', interval '1 day') as d
{% else %}
select cast(range as date) as date_day
from range(date '2025-01-01', date '2027-01-01', interval 1 day)
{% endif %}
