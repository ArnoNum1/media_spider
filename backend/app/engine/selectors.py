"""Minimal CSS to XPath translation for restored configuration-driven steps.

The original configuration files address elements with CSS selectors while the current
`SpiderFramework` works with XPath. This module converts the selector subset that the
restored platform configurations actually use:

* tag names, `#id`, `.class`
* descendant and child combinators
* attribute selectors: `[attr]`, `[attr=value]`, `[attr*=value]`
* `:nth-child(n)` (translated to a positional predicate)

Absolute selectors are used for page-level lookups. `relative=True` produces expressions that
the extraction helpers evaluate against a row node, e.g. `.//div[1]//span` (the first step is
anchored with a dot, later descendant steps use `//`).
"""

from __future__ import annotations

import re

SIMPLE_SELECTOR = re.compile(r"([a-zA-Z][\w-]*)?((?:[#.][\w-]+)*)((?:\[[^\]]+\])*)((?::[\w-]+(?:\([^)]*\))?)*)")
NTH_CHILD = re.compile(r":nth-child\((\d+)\)")
QUOTE = "'"


def css_to_xpath(selector: str, relative: bool = False) -> str:
    """Translate a CSS selector into an XPath expression."""
    text = (selector or "").strip()
    if not text:
        return ".//*" if relative else "//*"
    if text.startswith("//") or text.startswith("("):
        return text
    tokens = re.split(r"\s*([>\s])\s*", text)
    parts: list[str] = []
    combinator = " "
    for token in tokens:
        if token in {">", " "}:
            combinator = token
            continue
        parts.append(_convert_simple(token, combinator, relative, first=not parts))
        combinator = " "
    if not parts:
        return ".//*" if relative else "//*"
    return "".join(parts)


def _convert_simple(token: str, combinator: str, relative: bool, first: bool) -> str:
    """Convert one simple CSS selector into an XPath step."""
    match = SIMPLE_SELECTOR.fullmatch(token.strip())
    if not match:
        return ("." if relative and first else "") + "//" + token.strip()
    tag, id_and_classes, attributes, pseudo = match.groups()
    node = tag or "*"
    predicates: list[str] = []
    for chunk in re.findall(r"[.#][\w-]+", id_and_classes or ""):
        if chunk.startswith("#"):
            predicates.append(f"@id={QUOTE}{chunk[1:]}{QUOTE}")
        else:
            predicates.append(
                f"contains(concat({QUOTE} {QUOTE}, normalize-space(@class), {QUOTE} {QUOTE}), {QUOTE} {chunk[1:]} {QUOTE})"
            )
    for attribute in re.findall(r"\[[^\]]+\]", attributes or ""):
        body = attribute[1:-1]
        if "=" not in body:
            predicates.append(f"@{body}")
            continue
        name, _, value = body.partition("=")
        value = value.strip(QUOTE + '"')
        if "*=" in body:
            predicates.append(f"contains(@{name}, {QUOTE}{value}{QUOTE})")
        else:
            predicates.append(f"@{name}={QUOTE}{value}{QUOTE}")
    nth = NTH_CHILD.search(pseudo or "")
    if nth:
        predicates.append(nth.group(1))
    predicate = "[" + " and ".join(predicates) + "]" if predicates else ""
    if combinator == ">":
        prefix = "./" if (relative and first) else "/"
    else:
        prefix = ".//" if (relative and first) else "//"
    return f"{prefix}{node}{predicate}"
