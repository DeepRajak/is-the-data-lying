-- The key inside the file must agree with the feed and hour we read from it. This is what would
-- break if a folder named "hour=05" ever replaced the real time in the file.

select observation_id, feed_id, hour
from {{ ref('fct_observations') }}
where observation_id != feed_id || '|' || strftime(hour, '%Y-%m-%dT%H:%M:%SZ')
