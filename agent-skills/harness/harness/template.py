import re
from pathlib import Path

_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")


class TemplateError(ValueError):
    pass


def render(text, values, source="template"):
    names = set(_PLACEHOLDER.findall(text))
    missing = sorted(names - set(values))
    unused = sorted(set(values) - names)
    if missing:
        raise TemplateError("{0}: no value for {1}".format(source, ", ".join(missing)))
    if unused:
        raise TemplateError("{0}: no placeholder for {1}".format(source, ", ".join(unused)))
    return _PLACEHOLDER.sub(lambda match: str(values[match.group(1)]), text)


def render_file(path, values):
    with open(str(path), "r", encoding="utf-8", newline="") as source:
        text = source.read()
    return render(text, values, source=Path(path).name)
