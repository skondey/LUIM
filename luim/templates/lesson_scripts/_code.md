{# Fenced code / terminal block. Only called when a CodeSample is supplied. #}
{% macro block(sample) %}
{% if sample.caption %}
{{ sample.caption }}

{% endif %}
{{ sample.fence }}{{ sample.language }}
{{ sample.code }}
{{ sample.fence }}

{% endmacro %}
