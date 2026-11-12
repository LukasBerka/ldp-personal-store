"""A string/comment/IRI-aware token scan over SPARQL query text.

Both the engine (locating a template's WHERE group to inject parameters) and the store
(locating a dataset clause to strip) need to find keywords in query text without being
fooled by the same word inside a string literal, a comment, an IRI, a ``?where``
variable or an ``ex:where`` prefixed name. A regex over the raw text cannot tell these
apart; this scan can, because it consumes literals, comments and IRIs whole.
"""

from collections.abc import Iterator
from typing import Literal, NamedTuple

TokenKind = Literal["name", "iri", "open", "close"]

# Characters an IRIREF may not contain (SPARQL 1.1 grammar, rule [139]); a '<' whose
# span hits one of these before its '>' is a comparison operator, not an IRI.
_IRI_FORBIDDEN = frozenset('<"{}|^`\\')


class Token(NamedTuple):
    kind: TokenKind
    start: int
    end: int
    text: str


def iter_tokens(query: str) -> Iterator[Token]:
    """Yield the names, IRIs and braces of *query*; literals and comments yield nothing."""
    i = 0
    n = len(query)
    while i < n:
        ch = query[i]
        if ch == "#":
            nl = query.find("\n", i)
            i = n if nl == -1 else nl
            continue
        if ch in "'\"":
            quote = query[i : i + 3] if query[i : i + 3] in ("'''", '"""') else ch
            i += len(quote)
            while i < n:
                if query[i] == "\\":
                    i += 2
                    continue
                if query.startswith(quote, i):
                    i += len(quote)
                    break
                i += 1
            continue
        if ch == "<":
            j = i + 1
            while j < n and query[j] != ">" and query[j] not in _IRI_FORBIDDEN and query[j] > " ":
                j += 1
            if j < n and query[j] == ">":
                yield Token("iri", i, j + 1, query[i : j + 1])
                i = j + 1
            else:
                i += 1
            continue
        if ch == "{":
            yield Token("open", i, i + 1, ch)
            i += 1
            continue
        if ch == "}":
            yield Token("close", i, i + 1, ch)
            i += 1
            continue
        if ch.isalpha() or ch in "_?$:":
            # A whole name-ish token (keyword, ?/$ variable, or prefixed name), so a bare
            # keyword is matched only when it stands alone, not as the tail of ?where.
            start = i
            i += 1
            while i < n and (query[i].isalnum() or query[i] in "_-.:"):
                i += 1
            yield Token("name", start, i, query[start:i])
            continue
        i += 1


def scan_where_group(query: str) -> tuple[int | None, int | None, int | None]:
    """Offsets of the first ``{``, the ``WHERE`` keyword, and the ``{`` opening its group."""
    first_brace: int | None = None
    where_at: int | None = None
    where_brace: int | None = None
    for token in iter_tokens(query):
        if token.kind == "open":
            if first_brace is None:
                first_brace = token.start
            if where_at is not None and where_brace is None:
                where_brace = token.start
        elif token.kind == "name" and where_at is None and token.text.upper() == "WHERE":
            where_at = token.start
    return first_brace, where_at, where_brace


def find_where_keyword(query: str) -> int | None:
    return scan_where_group(query)[1]


class DatasetClauseSpan(NamedTuple):
    start: int
    end: int
    named: bool
    # The graph reference as written: an <IRI> or a prefixed name, still unresolved.
    graph: str


def find_dataset_clauses(query: str) -> list[DatasetClauseSpan]:
    """Locate every ``FROM [NAMED] <graph>`` clause outside literals, comments and groups.

    Dataset clauses sit only at the top level of a query, so a ``FROM`` nested in a
    group is not one; the caller still treats the parsed query as the authority on
    whether a clause exists and uses these spans only to cut it out of the text.
    """
    spans: list[DatasetClauseSpan] = []
    tokens = list(iter_tokens(query))
    depth = 0
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token.kind == "open":
            depth += 1
        elif token.kind == "close":
            depth = max(depth - 1, 0)
        elif depth == 0 and token.kind == "name" and token.text.upper() == "FROM":
            j = i + 1
            named = j < len(tokens) and tokens[j].kind == "name"
            named = named and tokens[j].text.upper() == "NAMED"
            if named:
                j += 1
            if j < len(tokens) and tokens[j].kind in ("iri", "name"):
                target = tokens[j]
                spans.append(DatasetClauseSpan(token.start, target.end, named, target.text))
                i = j
        i += 1
    return spans
