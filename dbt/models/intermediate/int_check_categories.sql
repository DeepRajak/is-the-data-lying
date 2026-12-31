-- All kinds present: did every kind of record that the contract expects appear at least once?

with compared as (

    select
        observation_id,
        record_count,
        expected_categories,
        coalesce(len(expected_categories), 0) as expected_count,
        -- A missing list must read as "nothing was seen", not as null, which would hide every absence
        [seen.category for seen in coalesce(category_counts, []) if seen.record_count > 0] as seen_kinds,
        [kind for kind in expected_categories if not list_contains(seen_kinds, kind)] as absent_kinds,
        case window_minutes
            when 60 then 'every hour'
            when 1440 then 'every 24 hours'
            else 'every ' || window_minutes || '-minute sample'
        end as every_window
    from {{ ref('int_check_inputs') }}

)

select
    observation_id,
    'categories' as check_name,
    case when expected_count > 0 then len(absent_kinds) end as observed_value,
    case
        when expected_count = 0 then 'not_measured'
        when len(absent_kinds) > 0 then 'fail'
        else 'pass'
    end as result,
    case
        when expected_count = 0 then 'The contract lists no expected kinds for this feed'
        when record_count = 0 then
            'No records of any kind; ' || {{ say_list('expected_categories', 'and') }}
            || case when expected_count = 1 then ' is' else ' are' end || ' expected in ' || every_window
        when len(absent_kinds) > 0 then
            'No ' || {{ say_list('absent_kinds', 'or') }} || ' records at all; they are expected in '
            || every_window
        else 'Every expected kind appeared: ' || {{ say_list('expected_categories', 'and') }}
    end as detail
from compared
