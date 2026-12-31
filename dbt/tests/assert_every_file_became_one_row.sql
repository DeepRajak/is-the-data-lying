-- An empty file reads as "no rows" instead of as an error, so an hour could vanish without a trace.
-- Counting the files as well as the rows makes that visible.

select files.file_count, observations.row_count
from (select count(*) as file_count from glob({{ build_file("raw/**/*.json") }})) as files
cross join (select count(*) as row_count from {{ ref('fct_observations') }}) as observations
where files.file_count != observations.row_count
