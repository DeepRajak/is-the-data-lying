-- One row per feed and hour: the seven results boiled down to one status.

select
    observation_id,
    feed_id,
    hour,
    case
        when count(*) filter (where result = 'fail') > 0 then 'broken'
        when count(*) filter (where result = 'warn') > 0 then 'suspicious'
        else 'healthy'
    end as status,
    count(*) filter (where result = 'pass') as checks_passed,
    count(*) filter (where result = 'not_measured') as checks_not_measured,
    coalesce(list(check_name order by check_order) filter (where result = 'fail'), []) as failed_checks,
    -- What to tell the reader first: fails, or warnings if nothing failed, in the order the checks
    -- are listed. Two at most, because one alone can hide the interesting half (a low count AND a
    -- kind of record that vanished), and more would no longer be a summary.
    coalesce(
        array_to_string((list(detail order by check_order) filter (where result = 'fail'))[1:2], '. '),
        array_to_string((list(detail order by check_order) filter (where result = 'warn'))[1:2], '. ')
    ) as main_problem
from {{ ref('fct_check_results') }}
group by observation_id, feed_id, hour
