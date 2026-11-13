"""Consumer-facing discovery container at ``/.engine/discovery``."""

from fastapi import APIRouter, Request, Response
from rdflib import BNode, Graph, Literal, URIRef
from rdflib.namespace import RDF

from ldp_common.apidocs import ADMIN_AUTH, CONSUMER_AUTH, UNAUTHORIZED, turtle_response
from ldp_common.rdfcontent import link_header
from ldp_common.viewmodel import parse_view_record
from ldp_common.vocabulary import (
    POD_TTL_PREFIX,
    DC_description,
    DC_title,
    LDP_BasicContainer,
    LDP_Container,
    LDP_contains,
    LDP_RDFSource,
    LDP_Resource,
    POD_optional,
    POD_parameter,
    POD_paramName,
    POD_paramType,
    POD_View,
)
from ldp_view_engine.authentication import EngineAdminDep, EngineConsumerDep, StorageDep
from ldp_view_engine.client import StorageClient, UpstreamNotFound
from ldp_view_engine.stats import StatsResponse, compute_stats

router = APIRouter(prefix="/.engine", tags=["discovery"])


async def _describe_member(
    graph: Graph, member: URIRef, storage: StorageClient, view_uri: str
) -> None:
    """Add the view's consumer-facing metadata to *graph*, rooted at *member*.

    A linked view whose record no longer exists is listed without metadata — the
    stale grant is the owner's to clean up, and discovery stays total.
    """
    try:
        record = await storage.read_graph(view_uri)
    except UpstreamNotFound:
        return
    view = parse_view_record(record, view_uri)
    graph.add((member, RDF.type, POD_View))
    graph.add((member, DC_title, Literal(view.title)))
    graph.add((member, DC_description, Literal(view.description)))
    for param in view.params:
        pnode = BNode()
        graph.add((member, POD_parameter, pnode))
        graph.add((pnode, POD_paramName, Literal(param.name)))
        graph.add((pnode, POD_paramType, Literal(param.type)))
        graph.add((pnode, POD_optional, Literal(param.optional)))


@router.get(
    "/discovery",
    operation_id="discoverViews",
    summary="List the views this grant unlocks (consumer)",
    description=(
        "A consumer client's entry point: an LDP Basic Container, synthesized per "
        "request, whose members are the views the presented token links. Each member "
        "carries `dcterms:title`, `dcterms:description`, and one `pod:parameter` node "
        "per query-string parameter (`pod:paramName`, `pod:paramType` of `str`, `int`, "
        "`iri`, `date`, or `dateTime`, and `pod:optional`) the view expects at "
        "`/.engine/views/{view_id}`. A parameter with `pod:optional false` is required: "
        "omitting it answers `422`. A grant with no views yields a valid empty container."
    ),
    response_class=Response,
    responses={
        200: turtle_response(
            "The discovery container.",
            "@prefix ldp: <http://www.w3.org/ns/ldp#> .\n"
            "@prefix dcterms: <http://purl.org/dc/terms/> .\n" + POD_TTL_PREFIX + "\n"
            "<https://pod.example/.engine/discovery> a ldp:BasicContainer ;\n"
            "    ldp:contains <https://pod.example/.engine/views/reading-list> .\n\n"
            "<https://pod.example/.engine/views/reading-list> a pod:View ;\n"
            '    dcterms:title "Reading list" ;\n'
            '    dcterms:description "Public books, filtered by author" ;\n'
            '    pod:parameter [ pod:paramName "author" ; pod:paramType "str" ;\n'
            "                    pod:optional false ] .",
        ),
        401: UNAUTHORIZED,
        502: {"description": "The engine could not reach storage (its credential may be revoked)."},
    },
    openapi_extra={"security": CONSUMER_AUTH},
)
async def discover(request: Request, storage: StorageDep, token: EngineConsumerDep) -> Response:
    engine_ns = str(request.app.state.engine_ns)
    system_views = str(request.app.state.system_ns) + "views/"
    container_uri = engine_ns + "discovery"
    subject = URIRef(container_uri)

    graph = Graph()
    graph.add((subject, RDF.type, LDP_Resource))
    graph.add((subject, RDF.type, LDP_RDFSource))
    graph.add((subject, RDF.type, LDP_BasicContainer))

    for view_uri in token.linked_view_uris:
        view_id = view_uri.removeprefix(system_views)
        # The member is an engine-namespace URI so the consumer never learns the
        # reserved .system/ URI it is derived from.
        member = URIRef(engine_ns + "views/" + view_id)
        graph.add((subject, LDP_contains, member))
        await _describe_member(graph, member, storage, view_uri)

    body = graph.serialize(format="turtle")
    return Response(
        content=body,
        media_type="text/turtle",
        headers={
            "Link": link_header([LDP_Resource, LDP_RDFSource, LDP_Container, LDP_BasicContainer]),
            "Allow": "GET, HEAD, OPTIONS",
        },
    )


@router.get(
    "/stats",
    operation_id="getStats",
    summary="Delivery statistics over the access log (owner)",
    description=(
        "Aggregates the immutable access log on demand: total deliveries, a per-view "
        "breakdown with each view's most recent delivery instant, and a per-grant "
        "breakdown keyed by token record URI — how often, by whom, and when. Counts "
        "reflect successful deliveries only, never denied attempts."
    ),
    responses={401: UNAUTHORIZED, 502: {"description": "The engine could not reach storage."}},
    openapi_extra={"security": ADMIN_AUTH},
)
async def stats(storage: StorageDep, token: EngineAdminDep) -> StatsResponse:
    # An owner management read over the access log, admin-gated and distinct from the
    # consumer-facing discovery listing above.
    return await compute_stats(storage)
