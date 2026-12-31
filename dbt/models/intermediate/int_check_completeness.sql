-- Fields filled in: the share of records that lack at least one required field.

with scored as (

    select
        observation_id,
        record_count,
        records_missing_required,
        things,
        -- With no records there is no share to judge
        records_missing_required / nullif(record_count, 0) as observed_value,
        missing_field_warn_above as warn_above,
        missing_field_fail_above as fail_above,
        {{ score('observed_value', 'warn_above', 'fail_above') }} as result,
        {{ quoted_limit() }} as quoted_limit
    from {{ ref('int_check_inputs') }}

)

select
    observation_id,
    'completeness' as check_name,
    observed_value,
    warn_above,
    fail_above,
    result,
    case
        when observed_value is null then 'There were no ' || things || ' to check'
        when result = 'not_measured' then 'No limit is set for this check'
        when records_missing_required = 0 then
            'Every one of ' || {{ say_count('record_count', 'things') }} || ' had all its required fields'
        -- Exact counts instead of a percentage, so that rounding cannot contradict the limit
        else format('{:,}', records_missing_required) || ' of ' || {{ say_count('record_count', 'things') }}
            || ' lacked a required field; the limit is ' || format('{:g}%', quoted_limit * 100)
    end as detail
from scored
