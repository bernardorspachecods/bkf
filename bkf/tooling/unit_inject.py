import os
import re


_DIRECTIVE_PATTERN = re.compile(r"^<!-- inject: (.*) -->$")


class InjectionError(Exception):
    pass


def _body_without_frontmatter(text):
    lines = text.split("\n")
    if lines and lines[0] == "---" and "---" in lines[1:]:
        lines = lines[lines.index("---", 1) + 1:]
    return "\n".join(lines).strip("\n")


def _read(path, guide_path):
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except OSError:
        raise InjectionError(
            "Error: {0} asks to inject {1}, which does not exist".format(guide_path, path)
        )


def guide_text(guide_path):
    directory = os.path.dirname(guide_path) or "."
    seen = set()
    output = []
    for line in _body_without_frontmatter(_read(guide_path, guide_path)).split("\n"):
        match = _DIRECTIVE_PATTERN.match(line)
        if not match:
            output.append(line)
            continue
        relative = match.group(1)
        if not relative.endswith(".md"):
            raise InjectionError(
                "Error: {0} asks to inject {1}, which is not a Markdown file".format(guide_path, relative)
            )
        path = directory + "/" + relative
        if not os.path.isfile(path):
            raise InjectionError(
                "Error: {0} asks to inject {1}, which does not exist".format(guide_path, path)
            )
        key = os.path.realpath(path)
        if key in seen:
            continue
        seen.add(key)
        output.append(_body_without_frontmatter(_read(path, guide_path)))
    return "\n".join(output)
