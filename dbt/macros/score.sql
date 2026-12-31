{#-
    Turns a number into pass, warn or fail by comparing it with the contract's limits.

    - A value exactly at a limit does not trip it, so the comparisons are strict.
    - A null limit is one the contract does not set, so it does not apply. `5 > null` is neither true
      nor false in SQL, so each limit is tested for null on purpose instead of relying on that.
    - Without a value, or without any limit, there is nothing to judge. The answer is then
      not_measured, because calling it a pass would claim something we never checked.
-#}
{% macro score(value, warn_above="null", fail_above="null", warn_below="null", fail_below="null") -%}
    case
        when {{ value }} is null then 'not_measured'
        when coalesce({{ warn_above }}, {{ fail_above }}, {{ warn_below }}, {{ fail_below }}) is null
            then 'not_measured'
        when {{ fail_above }} is not null and {{ value }} > {{ fail_above }} then 'fail'
        when {{ fail_below }} is not null and {{ value }} < {{ fail_below }} then 'fail'
        when {{ warn_above }} is not null and {{ value }} > {{ warn_above }} then 'warn'
        when {{ warn_below }} is not null and {{ value }} < {{ warn_below }} then 'warn'
        else 'pass'
    end
{%- endmacro %}


{#- The limit to quote in a sentence: the one that was tripped, or else the first one that would be. -#}
{% macro quoted_limit() -%}
    case when result = 'fail' then fail_above else coalesce(warn_above, fail_above) end
{%- endmacro %}


{#- The more serious of two results. Something we could not measure never hides something we could. -#}
{% macro worst(first, second) -%}
    case
        when 'fail' in ({{ first }}, {{ second }}) then 'fail'
        when 'warn' in ({{ first }}, {{ second }}) then 'warn'
        when 'pass' in ({{ first }}, {{ second }}) then 'pass'
        else 'not_measured'
    end
{%- endmacro %}
