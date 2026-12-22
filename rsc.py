"""Minimal reader for the React Server Components payload embedded in Next.js pages.

Next.js streams page data as `self.__next_f.push([1, "<chunk>"])` script tags. Joined,
the chunks form rows of `<hex id>:<payload>`, where a payload is JSON, a length-prefixed
text blob (`T<hex byte length>,<text>`), or a tagged row (imports, hints...) we skip.
Inside JSON, strings like `"$1f"` or `"$f:props:children:0"` point at other rows.
"""

import json
import re

from bs4 import BeautifulSoup

_REF = re.compile(r"^\$([0-9a-f]+)(?::(.*))?$")
_JSON_START = set(b'[{"-0123456789tfn')


def extract_flight(html):
    soup = BeautifulSoup(html, "html.parser")
    payload = []
    for script in soup.find_all("script"):
        text = script.string or ""
        match = re.match(r"\s*self\.__next_f\.push\((.*)\)\s*;?\s*$", text, re.S)
        if not match:
            continue
        chunk = json.loads(match.group(1))
        if len(chunk) > 1 and chunk[0] == 1 and isinstance(chunk[1], str):
            payload.append(chunk[1])
    return "".join(payload)


def parse_rows(flight):
    data = flight.encode("utf-8")
    rows = {}
    pos = 0
    while pos < len(data):
        colon = data.find(b":", pos)
        if colon == -1:
            break
        row_id = data[pos:colon].decode().strip()
        pos = colon + 1
        if data[pos : pos + 1] == b"T":
            comma = data.find(b",", pos)
            length = int(data[pos + 1 : comma], 16)
            rows[row_id] = data[comma + 1 : comma + 1 + length].decode("utf-8")
            pos = comma + 1 + length
            continue
        end = data.find(b"\n", pos)
        end = len(data) if end == -1 else end
        line = data[pos:end]
        pos = end + 1
        if line and line[0] in _JSON_START:
            rows[row_id] = json.loads(line)
    return rows


class Flight:
    def __init__(self, html):
        self.rows = parse_rows(extract_flight(html))

    def _follow(self, ref, resolving):
        match = _REF.match(ref)
        row_id, path = match.group(1), match.group(2)
        if row_id not in self.rows:
            return ref
        value = self.rows[row_id]
        for step in path.split(":") if path else []:
            if isinstance(value, str) and _REF.match(value):
                value = self._follow(value, resolving)
            if isinstance(value, list):
                # A React element is ["$", type, key, props].
                if step == "props" and len(value) == 4 and value[0] == "$":
                    value = value[3]
                else:
                    value = value[int(step)]
            else:
                value = value[step]
        return self.resolve(value, resolving | {ref})

    def resolve(self, value, resolving=frozenset()):
        if isinstance(value, dict):
            return {k: self.resolve(v, resolving) for k, v in value.items()}
        if isinstance(value, list):
            return [self.resolve(v, resolving) for v in value]
        if isinstance(value, str) and value.startswith("$"):
            if value == "$undefined":
                return None
            if value.startswith("$$"):
                return value[1:]
            if _REF.match(value) and value not in resolving:
                return self._follow(value, resolving)
        return value

    def find_all(self, predicate):
        """Yield every dict (resolved) in any row for which predicate(dict) is true."""

        def walk(value):
            if isinstance(value, dict):
                if predicate(value):
                    yield self.resolve(value)
                for v in value.values():
                    yield from walk(v)
            elif isinstance(value, list):
                for v in value:
                    yield from walk(v)

        for row in self.rows.values():
            yield from walk(row)
