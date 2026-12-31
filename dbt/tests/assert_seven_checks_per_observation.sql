-- Starts from the observations, so one with no check results at all is caught too.

select observations.observation_id, count(distinct results.check_name) as checks_found
from {{ ref('fct_observations') }} as observations
left join {{ ref('fct_check_results') }} as results using (observation_id)
group by observations.observation_id
having count(*) != 7 or count(distinct results.check_name) != 7
