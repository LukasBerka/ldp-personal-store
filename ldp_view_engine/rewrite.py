"""Rewrite upstream binary URIs in a view's CONSTRUCT result into gated proxy URLs."""

from urllib.parse import quote

from rdflib import Graph, URIRef
from rdflib.term import Node

from ldp_view_engine.client import StorageClient

# Only binaries are proxied. An RDF resource's URI in a result stays a bare identifier: its
# content would be the full stored document, not the view's slice, and the data plane that
# could dereference it requires the owner credential. A binary's metadata sidecar types the
# binary's own URI as ldp:NonRDFSource in the data scope, so this query needs neither the
# engine's state nor a store-specific per-resource graph.
_BINARY_URIS_QUERY = "SELECT DISTINCT ?r WHERE { ?r a <http://www.w3.org/ns/ldp#NonRDFSource> }"


async def select_binary_uris(storage: StorageClient) -> set[str]:
    """The URIs of every LDP-NR in the data source."""
    return {row["r"] for row in await storage.select_data(_BINARY_URIS_QUERY) if "r" in row}


async def rewrite_upstream_uris(
    graph: Graph,
    data_source_base: str,
    engine_base: str,
    view_id: str,
    bound_params: dict[str, str],
    storage: StorageClient,
) -> Graph:
    """Return a new graph with upstream binary URIs rewritten to engine proxy URLs.

    An "upstream" URI is one under *data_source_base* — the namespace the data source's
    resources carry — which is independent of the engine's own public base.
    """
    candidates: set[URIRef] = set()
    for subject, _, obj in graph:
        for term in (subject, obj):
            if isinstance(term, URIRef) and str(term).startswith(data_source_base):
                candidates.add(term)
    if not candidates:
        return graph

    binaries = await select_binary_uris(storage)
    mapping: dict[URIRef, URIRef] = {}
    for uri in candidates:
        if str(uri) in binaries:
            pairs = {"uri": str(uri), **bound_params}
            query_string = "&".join(
                f"{quote(key, safe='')}={quote(value, safe='')}" for key, value in pairs.items()
            )
            mapping[uri] = URIRef(f"{engine_base}blob/{view_id}?{query_string}")

    def remap(term: Node) -> Node:
        return mapping[term] if isinstance(term, URIRef) and term in mapping else term

    out = Graph()
    for subject, predicate, obj in graph:
        out.add((remap(subject), predicate, remap(obj)))
    return out
