-- An hour from the future would stay the "newest" one and hide everything that happens until then.
-- One hour of slack covers a run that starts just before the hour changes.

select observation_id, hour
from {{ ref('fct_observations') }}
where hour > {{ run_time() }} + interval 1 hour
