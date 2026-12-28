"""A plugin's stylesheet, holding only inside what is marked as that plugin's.

Marked with `data-plugin`: its pages, its part of the top bar, its dialogs, its to-do cards and what it adds to other
pages. `@scope` keeps the rules in there and out of another plugin's part. Left alone, `@scope` would also read every
selector as "somewhere below the marked element", so `#view-mine .row` or `[data-theme="light"] .row` would match
nothing. Each selector therefore ends in `:where(:scope, *)`: what is styled has to be inside, what it is found by does
not, and the weight of the selector stays the same.
"""
import re

INSIDE = ":where(:scope, *)"
# What a brace, comma or semicolon inside of does not count.
WHOLE = re.compile(r'/\*.*?(?:\*/|\Z)|"(?:\\.|[^"\\\n])*"?|\'(?:\\.|[^\'\\\n])*\'?|url\(\s*[^"\'\s)][^)]*\)|\\.', re.S | re.I)
# At-rules holding rules of their own. The others (@keyframes, @font-face…) are passed on as they are.
GROUPS = re.compile(r"\s*@(?:media|supports|container|layer|starting-style)\b", re.I)
PSEUDO_ELEMENT = re.compile(r"::|:(?=(?:before|after|first-line|first-letter)\b)", re.I)
COMMENT = re.compile(r"/\*.*?(?:\*/|\Z)", re.S)


def _find(text, start, wanted):
    """Where the first of `wanted` stands outside strings, comments and brackets; the end of the text without one."""
    index, depth = start, 0
    while index < len(text):
        whole = WHOLE.match(text, index)
        if whole:
            index = whole.end()
            continue
        char = text[index]
        if depth == 0 and char in wanted:
            return index
        if char in "([":
            depth += 1
        elif char in ")]":
            depth = max(0, depth - 1)
        index += 1
    return len(text)


def _block_end(text, start):
    """The closing brace of the block whose inside starts at `start`."""
    depth = 1
    index = start
    while index < len(text):
        whole = WHOLE.match(text, index)
        if whole:
            index = whole.end()
            continue
        if text[index] == "{":
            depth += 1
        elif text[index] == "}":
            depth -= 1
            if not depth:
                return index
        index += 1
    return len(text)


def _selector(text):
    """One selector, held to the inside: the addition goes before a pseudo-element, which has to stay last."""
    body = text.rstrip()
    index = 0
    while index < len(body):
        index = _find(body, index, ":")
        if PSEUDO_ELEMENT.match(body, index):
            break
        index += 1
    index = min(index, len(body))
    return body[:index] + INSIDE + body[index:] + text[len(body):] if body.strip() else text


def _selectors(prelude):
    prelude = COMMENT.sub("", prelude)
    parts, start = [], 0
    while True:
        end = _find(prelude, start, ",")
        parts.append(_selector(prelude[start:end]))
        if end >= len(prelude):
            return ",".join(parts)
        start = end + 1


def _rules(css):
    out, index = [], 0
    while index < len(css):
        end = _find(css, index, "{;}")
        prelude = css[index:end]
        if end >= len(css):
            break  # a rule without a body is dropped, as the browser would
        if css[end] == "}":  # one too many: it must not close the scope
            index = end + 1
            continue
        if css[end] == ";":
            out.append(prelude + ";")
            index = end + 1
            continue
        close = _block_end(css, end + 1)
        body = css[end + 1:close]
        if GROUPS.match(COMMENT.sub("", prelude)):
            body = _rules(body)
        elif not COMMENT.sub("", prelude).lstrip().startswith("@"):
            prelude = re.match(r"\s*", prelude).group() + _selectors(prelude).lstrip()
        out.append(prelude + "{" + body + "}")
        index = close + 1
    return "".join(out)


def scoped_style(ident, css):
    mine = f'[data-plugin="{ident}"]'
    return f"@scope ({mine}) to ([data-plugin]:not({mine})) {{\n{_rules(css).strip()}\n}}\n"
