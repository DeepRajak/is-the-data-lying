{#-
    A file in the build folder, as a quoted SQL string. The folder's own name is taken literally:

    - "[" would start a wildcard. Nothing would match, and every feed would quietly become unknown.
      "[[]" is how a pattern says "a real bracket".
    - A single quote would end the SQL string, so it is doubled.
-#}
{% macro build_file(name) -%}
    {%- set folder = var("build_dir") | replace("[", "[[]") -%}
    '{{ (folder ~ "/" ~ name) | replace("'", "''") }}'
{%- endmacro %}


{#- Every time in this project is UTC. A fixed format stops the build on a malformed time, and keeps
    the time zone of whichever machine runs this out of the result. -#}
{% macro parse_utc(text) -%}
    strptime({{ text }}, '%Y-%m-%dT%H:%M:%SZ')
{%- endmacro %}


{#- "Now" is the run time that was passed in, never the clock, so any run can be repeated. -#}
{% macro run_time() -%}
    {{ parse_utc("'" ~ var("as_of") ~ "'") }}
{%- endmacro %}
