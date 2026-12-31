-- On time: how far behind the data was and, where that says too little, how old its newest record was.

with scored as (

    select
        observation_id,
        feed_id,
        delay_seconds as observed_value,
        quiet_seconds,
        freshness_warn_above as warn_above,
        freshness_fail_above as fail_above,
        {{ score('observed_value', 'warn_above', 'fail_above') }} as delay_result,
        {{ score('quiet_seconds', 'quiet_warn_above', 'quiet_fail_above') }} as quiet_result,
        {{ worst('delay_result', 'quiet_result') }} as result,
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
        -- The file can be new while the catalogue behind it stands still
        when quiet_result in ('warn', 'fail') and quiet_result = result then
            'The newest record was ' || {{ say_duration('quiet_seconds') }}
            || ' old, so the feed may have stopped growing'
        -- A past hour that is filled in later has no delay to measure
        when observed_value is null then 'The delay could not be measured for this hour'
        when result = 'not_measured' then 'No limit is set for this check'
        when feed_id = 'usgs' then 'The file was made ' || {{ say_duration('observed_value') }}
            || ' before we read it; the limit is ' || {{ say_duration('quoted_limit') }}
        else 'The data was ' || {{ say_duration('observed_value') }}
            || ' behind; the limit is ' || {{ say_duration('quoted_limit') }}
    end as detail
from scored
