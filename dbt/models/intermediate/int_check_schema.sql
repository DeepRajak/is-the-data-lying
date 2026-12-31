-- Expected shape: a required field that is gone from every record is a fail. A field we have never
-- seen before, or records we could not read, are worth a warning.

with compared as (

    select
        observation_id,
        record_count,
        invalid_record_count,
        unexpected_fields,
        known_fields,
        [gone.field for gone in missing_fields if gone.missing_count >= record_count] as absent_fields,
        len(absent_fields) + len(unexpected_fields) + invalid_record_count as problem_count,
        case
            when len(absent_fields) > 0 then 'fail'
            when problem_count > 0 then 'warn'
            when record_count = 0 then 'not_measured'
            else 'pass'
        end as result
    from {{ ref('int_check_inputs') }}

)

select
    observation_id,
    'schema' as check_name,
    case when result != 'not_measured' then problem_count end as observed_value,
    result,
    case
        when result = 'not_measured' then 'There were no records to check'
        when result = 'fail' then
            'Required fields missing from every record: ' || array_to_string(absent_fields, ', ')
        when result = 'warn' then
            concat_ws(
                '; ',
                -- Field names come from the outside world, so only a few are quoted, and only their start
                case when len(unexpected_fields) > 0 then
                    'Fields we did not expect: '
                    || array_to_string([left(field, 40) for field in unexpected_fields[1:3]], ', ')
                end
                || case when len(unexpected_fields) > 3 then
                    ' and ' || (len(unexpected_fields) - 3) || ' more' else ''
                end,
                case when invalid_record_count > 0 then
                    {{ say_count('invalid_record_count', "'records'") }} || ' could not be read'
                end
            )
        -- Some feeds have no list of known fields, and then we cannot claim that nothing new appeared
        when known_fields is null then 'Every required field appeared and every record could be read'
        else 'Every required field appeared, nothing unknown did, and every record could be read'
    end as detail
from compared
