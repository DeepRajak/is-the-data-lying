-- No repeats: the share of records whose id had already been seen in the same window.

with scored as (

    select
        observation_id,
        record_count,
        duplicate_count,
        things,
        -- With no records there is no share to judge
        duplicate_count / nullif(record_count, 0) as observed_value,
        duplicate_warn_above as warn_above,
        duplicate_fail_above as fail_above,
        {{ score('observed_value', 'warn_above', 'fail_above') }} as result,
        {{ quoted_limit() }} as quoted_limit
    from {{ ref('int_check_inputs') }}

)

select
    observation_id,
    'duplicates' as check_name,
    observed_value,
    warn_above,
    fail_above,
    result,
    case
        when observed_value is null then 'There were no ' || things || ' to check'
        when result = 'not_measured' then 'No limit is set for this check'
        when duplicate_count = 0 then
            'No repeated ids in ' || {{ say_count('record_count', 'things') }}
        -- Exact counts instead of a percentage, so that rounding cannot contradict the limit
        else format('{:,}', duplicate_count) || ' of ' || {{ say_count('record_count', 'things') }}
            || ' had an id already seen; the limit is ' || format('{:g}%', quoted_limit * 100)
    end as detail
from scored
