{#- Small cross-database helpers so the project runs on DuckDB and PostgreSQL. -#}

{% macro days_between(start, end) %}{{ return(adapter.dispatch('days_between')(start, end)) }}{% endmacro %}
{% macro default__days_between(start, end) %}date_diff('day', cast({{ start }} as date), cast({{ end }} as date)){% endmacro %}
{% macro postgres__days_between(start, end) %}(cast({{ end }} as date) - cast({{ start }} as date)){% endmacro %}

{% macro hours_between(start, end) %}{{ return(adapter.dispatch('hours_between')(start, end)) }}{% endmacro %}
{% macro default__hours_between(start, end) %}(date_diff('minute', cast({{ start }} as timestamp), cast({{ end }} as timestamp)) / 60.0){% endmacro %}
{% macro postgres__hours_between(start, end) %}(extract(epoch from (cast({{ end }} as timestamp) - cast({{ start }} as timestamp))) / 3600.0){% endmacro %}

{% macro add_days(d, n) %}{{ return(adapter.dispatch('add_days')(d, n)) }}{% endmacro %}
{% macro default__add_days(d, n) %}(cast({{ d }} as date) + cast({{ n }} as integer)){% endmacro %}
{% macro postgres__add_days(d, n) %}(cast({{ d }} as date) + cast({{ n }} as integer)){% endmacro %}

{% macro date_spine(start_date, end_date) %}{{ return(adapter.dispatch('date_spine')(start_date, end_date)) }}{% endmacro %}
{% macro default__date_spine(start_date, end_date) %}
    select cast(range as date) as date_day
    from range(date '{{ start_date }}', date '{{ end_date }}' + interval 1 day, interval 1 day)
{% endmacro %}
{% macro postgres__date_spine(start_date, end_date) %}
    select cast(d as date) as date_day
    from generate_series(date '{{ start_date }}', date '{{ end_date }}', interval '1 day') as d
{% endmacro %}

{% macro money(expr) %}cast(round(cast({{ expr }} as numeric), 2) as numeric(18, 2)){% endmacro %}

{% macro safe_divide(numerator, denominator) %}(cast({{ numerator }} as numeric) / nullif(cast({{ denominator }} as numeric), 0)){% endmacro %}

{% macro pct(numerator, denominator) %}round({{ safe_divide(numerator, denominator) }} * 100, 2){% endmacro %}

{% macro cents_to_dollars(column) %}{{ money(column ~ ' / 100.0') }}{% endmacro %}
