"""Thread-safe access to rdflib's SPARQL parser.

rdflib parses SPARQL with a module-global pyparsing grammar, and pyparsing grammars
are not safe to run from several threads at once: concurrent parses corrupt each
other's state and fail with spurious ``TypeError`` exceptions. FastAPI runs the pod's
synchronous handlers in a threadpool, so every parse in the process, including the one
rdflib performs inside ``Graph.query``, must hold :data:`SPARQL_PARSER_LOCK`.
"""

import threading

from pyparsing import ParseResults
from rdflib.plugins.sparql.parser import parseQuery

SPARQL_PARSER_LOCK = threading.RLock()


def parse_query(query: str) -> ParseResults:
    """``rdflib.plugins.sparql.parser.parseQuery`` under the process-wide parser lock."""
    with SPARQL_PARSER_LOCK:
        return parseQuery(query)
