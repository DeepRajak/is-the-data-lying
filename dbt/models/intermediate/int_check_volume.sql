-- Normal amount: the record count as a share of the feed's fixed baseline.

with scored as (

    select
        observation_id,
        record_count,
        baseline_count,
        things,
        -- Without a usable baseline there is no ratio, and so nothing to judge. This must not be left
        -- to the division: DuckDB says 5 / 0 is infinity, which would look like a very busy hour.
        case when baseline_count > 0 then record_count / baseline_count end as observed_value,
        volume_warn_below as warn_below,
        volume_fail_below as fail_below,
        volume_warn_above as warn_above,
        volume_fail_above as fail_above,
        {{ score('observed_value', 'warn_above', 'fail_above', 'warn_below', 'fail_below') }} as result
    from {{ ref('int_check_inputs') }}

)

select
    observation_id,
    'volume' as check_name,
    observed_value,
    warn_below,
    fail_below,
    warn_above,
    fail_above,
    result,
    case
        when observed_value is null then
            {{ say_count('record_count', 'things') }} || '; there is no usual amount to compare this with'
        when result = 'not_measured' then 'No limit is set for this check'
        when record_count = 0 then
            'No ' || things || ' at all; the usual number is ' || format('{:,}', round(baseline_count)::bigint)
        else
            {{ say_count('record_count', 'things') }} || ', ' || {{ say_percent('observed_value') }}
            || ' of the usual ' || format('{:,}', round(baseline_count)::bigint)
            -- An odd-looking number that passes needs its rule beside it
            || coalesce('; we warn below ' || round(warn_below * 100)::int || '%', '')
    end as detail
from scored
