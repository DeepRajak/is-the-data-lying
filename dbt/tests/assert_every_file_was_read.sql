-- A file that is empty or cut short can read as "no rows" instead of as an error. Then hours would
-- vanish without a trace, so every file has to have given at least one row.

select files.file
from glob({{ build_file("raw/**/*.json") }}) as files
where files.file not in (select source_file from {{ ref('fct_observations') }})
