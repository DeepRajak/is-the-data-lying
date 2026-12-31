-- Reachable: could our checker read the feed at all? A failed read still gets this check.
-- The wording says "our checker" because the feed may work perfectly well for other people.

select
    observation_id,
    'availability' as check_name,
    (fetch_status = 'ok')::int as observed_value,
    case when fetch_status = 'ok' then 'pass' else 'fail' end as result,
    case
        when fetch_status = 'ok' and attempts = 1 then 'Our checker read the feed on the first attempt'
        when fetch_status = 'ok' then
            'Our checker read the feed after ' || {{ say_count('attempts', "'attempts'") }}
        when fetch_status = 'missing' then
            'There was nothing to read for this hour when our checker looked'
        when fetch_status = 'unreachable' then
            -- "Unreachable" also covers a server with a fault of its own, and one that starts to
            -- answer and then stalls. The code we got, if any, tells these apart. A server that
            -- refuses our checker is not here: the collector stores nothing for that.
            case
                when http_status is null then 'Could not be reached from our checker'
                when http_status >= 400 then 'Answered requests from our checker with an error'
                else 'Did not finish answering requests from our checker'
            end || ' after ' || {{ say_count('attempts', "'attempts'") }}
        when fetch_status = 'invalid' then 'Our checker could not make sense of what it received'
    end
    -- Only an error code is worth quoting. "200 OK" next to a failure would just confuse.
    || case when http_status >= 400 then ' (HTTP ' || http_status || ')' else '' end as detail
from {{ ref('fct_observations') }}
