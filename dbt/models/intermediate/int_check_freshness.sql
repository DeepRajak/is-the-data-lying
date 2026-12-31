-- On time: how far behind the data was.

with scored as (

    select
        observation_id,
        feed_id,
        delay_seconds as observed_value,
        freshness_warn_above as warn_above,
        freshness_fail_above as fail_above,
        {{ score('observed_value', 'warn_above', 'fail_above') }} as result,
        {{ quoted_limit() }} as quoted_limit
    from {{ ref('int_check_inputs') }}

)

select
    observation_id,
    'freshness' as check_name,
    observed_value,
    warn_above,
    fail_above,
    result,
    case
        -- A past hour that is filled in later has no delay to measure
        when observed_value is null then 'The delay could not be measured for this hour'
        when result = 'not_measured' then 'No limit is set for this check'
        -- For USGS we know the age of the file, not of the newest earthquake in it
        when feed_id = 'usgs' then 'The file was made ' || {{ say_duration('observed_value') }}
            || ' before we read it; the limit is ' || {{ say_duration('quoted_limit') }}
        else 'The data was ' || {{ say_duration('observed_value') }}
            || ' behind; the limit is ' || {{ say_duration('quoted_limit') }}
    end as detail
from scored
