from fastapi.testclient import TestClient
from rdflib import Graph, URIRef
from rdflib.compare import isomorphic
from rdflib.namespace import DCTERMS

from ldp_common.vocabulary import POD_tokenHash
from tests.support import (
    TURTLE,
    bearer,
    create_view,
    issue_consumer_token,
    policy_id_from_record_uri,
    put_policy,
    view_turtle,
)

_OWNED = b'<http://test.localhost/alice> <http://example.org/name> "Alice" .'
# A constant CONSTRUCT with an empty WHERE emits a fixed triple regardless of pod
# contents, so the delivered slice is deterministic and can be asserted exactly.
_SLICE_TEMPLATE = "CONSTRUCT { <urn:ex:alice> <urn:ex:knows> <urn:ex:bob> } WHERE {}"
_SLICE_TRIPLE = (
    URIRef("urn:ex:alice"),
    URIRef("urn:ex:knows"),
    URIRef("urn:ex:bob"),
)

# One public and one private resource, so a filtering view can be shown to deliver
# the public projection and withhold the private resource entirely.
_PUBLIC = (
    b'<http://test.localhost/alice> <http://example.org/visibility> "public" .\n'
    b'<http://test.localhost/alice> <http://example.org/name> "Alice Public" .'
)
_PRIVATE = (
    b'<http://test.localhost/secret> <http://example.org/visibility> "private" .\n'
    b'<http://test.localhost/secret> <http://example.org/ssn> "999-99-9999" .'
)
_FILTER_TEMPLATE = (
    "CONSTRUCT { ?s <http://example.org/name> ?n } "
    'WHERE { ?s <http://example.org/visibility> "public" ; <http://example.org/name> ?n }'
)


def _record_id(record_uri: str) -> str:
    return record_uri.rsplit("/", 1)[-1]


def _graph(text: str) -> Graph:
    graph = Graph()
    graph.parse(data=text, format="turtle")
    return graph


def test_owner_stores_and_reads_back_data(client: TestClient, admin_token: str) -> None:
    """The owner PUTs an RDF resource into the pod and reads back the same graph."""
    created = client.put("/alice", content=_OWNED, headers={**bearer(admin_token), **TURTLE})
    assert created.status_code == 201, created.text

    fetched = client.get("/alice", headers=bearer(admin_token))
    assert fetched.status_code == 200
    assert isomorphic(_graph(fetched.text), _graph(_OWNED.decode()))


def test_owner_shares_view_slice_with_consumer(client: TestClient, admin_token: str) -> None:
    view_uri, view_id = create_view(client, admin_token, template=_SLICE_TEMPLATE)
    token, _ = issue_consumer_token(client, admin_token, linked_view_uri=view_uri)

    delivered = client.get(f"/.engine/views/{view_id}", headers=bearer(token))
    assert delivered.status_code == 200

    expected = Graph()
    expected.add(_SLICE_TRIPLE)
    assert isomorphic(_graph(delivered.text), expected)


def test_view_exposes_only_the_selected_subset(client: TestClient, admin_token: str) -> None:
    owner = {**bearer(admin_token), **TURTLE}
    client.put("/alice", content=_PUBLIC, headers=owner)
    client.put("/secret", content=_PRIVATE, headers=owner)

    view_uri, view_id = create_view(client, admin_token, template=_FILTER_TEMPLATE)
    token, _ = issue_consumer_token(client, admin_token, linked_view_uri=view_uri)

    delivered = client.get(f"/.engine/views/{view_id}", headers=bearer(token))
    assert delivered.status_code == 200

    slice_graph = _graph(delivered.text)
    # Exactly the public projection: the one selected triple and nothing else.
    assert len(slice_graph) == 1
    assert "Alice Public" in {str(obj) for _, _, obj in slice_graph}

    # The private resource never leaks — not its value, its marker, nor its name.
    assert "999-99-9999" not in delivered.text
    assert "secret" not in delivered.text
    assert "private" not in delivered.text


def test_consumer_without_valid_token_denied(client: TestClient, admin_token: str) -> None:
    _, view_id = create_view(client, admin_token, template=_SLICE_TEMPLATE)

    missing = client.get(f"/.engine/views/{view_id}")
    assert missing.status_code == 401
    assert missing.headers["WWW-Authenticate"] == "Bearer"

    garbage = client.get(f"/.engine/views/{view_id}", headers=bearer("not-a-real-token"))
    assert garbage.status_code == 401
    assert garbage.headers["WWW-Authenticate"] == "Bearer"


def test_consumer_token_confined_to_its_slice(client: TestClient, admin_token: str) -> None:
    client.put("/alice", content=_OWNED, headers={**bearer(admin_token), **TURTLE})
    granted_uri, granted_id = create_view(client, admin_token, template=_SLICE_TEMPLATE)
    _, other_id = create_view(client, admin_token, template=_SLICE_TEMPLATE)
    token, _ = issue_consumer_token(client, admin_token, linked_view_uri=granted_uri)

    assert client.get(f"/.engine/views/{granted_id}", headers=bearer(token)).status_code == 200

    # A view the grant does not link is outside its scope.
    assert client.get(f"/.engine/views/{other_id}", headers=bearer(token)).status_code == 403

    # The consumer credential cannot reach the raw store or the query endpoint at all.
    assert client.get("/alice", headers=bearer(token)).status_code == 401
    query = {"query": "ASK { ?s ?p ?o }"}
    assert client.get("/sparql", params=query, headers=bearer(token)).status_code == 401


def test_revoked_token_denied(client: TestClient, admin_token: str) -> None:
    view_uri, view_id = create_view(client, admin_token, template=_SLICE_TEMPLATE)
    token, record_uri = issue_consumer_token(client, admin_token, linked_view_uri=view_uri)

    assert client.get(f"/.engine/views/{view_id}", headers=bearer(token)).status_code == 200

    revoked = client.delete(
        f"/.system/tokens/{_record_id(record_uri)}", headers=bearer(admin_token)
    )
    assert revoked.status_code == 204

    assert client.get(f"/.engine/views/{view_id}", headers=bearer(token)).status_code == 401


def test_policy_limit_denies_past_bound(client: TestClient, admin_token: str) -> None:
    view_uri, view_id = create_view(client, admin_token, template=_SLICE_TEMPLATE)
    token, record_uri = issue_consumer_token(client, admin_token, linked_view_uri=view_uri)

    bounded = put_policy(
        client, admin_token, policy_id_from_record_uri(record_uri), max_retrievals=1
    )
    assert bounded.status_code in (200, 201), bounded.text

    assert client.get(f"/.engine/views/{view_id}", headers=bearer(token)).status_code == 200
    assert client.get(f"/.engine/views/{view_id}", headers=bearer(token)).status_code == 403


def test_string_parameter_cannot_widen_scope_to_engine_state(
    client: TestClient, admin_token: str
) -> None:
    """A parameter value is data, never query text: spelling the state-graph clause in a
    string parameter must not let a generic view read the token records."""
    client.put("/alice", content=_OWNED, headers={**bearer(admin_token), **TURTLE})
    view_uri, view_id = create_view(
        client,
        admin_token,
        template="CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o . BIND(?q AS ?probe) }",
        params=[{"name": "q", "type": "str"}],
    )
    token, _ = issue_consumer_token(client, admin_token, linked_view_uri=view_uri)

    delivered = client.get(
        f"/.engine/views/{view_id}",
        params={"q": "x FROM <urn:ldp:engine-state>"},
        headers=bearer(token),
    )
    assert delivered.status_code == 200, delivered.text

    graph = _graph(delivered.text)
    # The query did run over the data: the owner's own resource is in the result.
    assert "Alice" in {str(obj) for _, _, obj in graph}
    assert not list(graph.triples((None, POD_tokenHash, None)))
    assert not any(str(s).startswith("http://test.localhost/.system/") for s in graph.subjects())


_EVENT = (
    b'<http://test.localhost/standup> <http://example.org/title> "Standup" .\n'
    b'<http://test.localhost/standup> <http://example.org/privateNote> "do not share" .'
)
_EVENT_TEMPLATE = (
    "CONSTRUCT { ?e <http://example.org/title> ?t } WHERE { ?e <http://example.org/title> ?t }"
)


def test_rdf_resource_named_in_a_result_never_leaves_the_pod(
    client: TestClient, admin_token: str
) -> None:
    """Only the CONSTRUCT result leaves the pod: an RDF resource the result names keeps its
    own URI, and no engine route hands the consumer the full stored document behind it."""
    event_uri = "http://test.localhost/standup"
    client.put("/standup", content=_EVENT, headers={**bearer(admin_token), **TURTLE})
    view_uri, view_id = create_view(client, admin_token, template=_EVENT_TEMPLATE)
    token, _ = issue_consumer_token(client, admin_token, linked_view_uri=view_uri)

    delivered = client.get(f"/.engine/views/{view_id}", headers=bearer(token))
    assert delivered.status_code == 200
    graph = _graph(delivered.text)
    assert set(graph.subjects()) == {URIRef(event_uri)}
    assert "/.engine/blob/" not in delivered.text

    proxied = client.get(
        f"/.engine/blob/{view_id}", params={"uri": event_uri}, headers=bearer(token)
    )
    assert proxied.status_code == 404

    direct = client.get("/standup", headers=bearer(token))
    assert direct.status_code == 401

    for response in (delivered, proxied, direct):
        assert "do not share" not in response.text
        assert "privateNote" not in response.text


def test_binary_named_like_an_rdf_document_is_refused(client: TestClient, admin_token: str) -> None:
    """A binary ending in .ttl would share its file with an RDF resource and break the next
    boot, so the pod refuses it up front and points at its published constraints."""
    refused = client.put(
        "/notes.ttl",
        content=b"plain words",
        headers={**bearer(admin_token), "Content-Type": "text/plain"},
    )
    assert refused.status_code == 409
    assert "constrainedBy" in refused.headers["link"]


def test_view_slug_never_silently_replaces_an_existing_view(
    client: TestClient, admin_token: str
) -> None:
    """POST with a taken Slug conflicts; PUT on the view URI stays the explicit update path."""
    body = {**bearer(admin_token), **TURTLE, "Slug": "schedule"}
    first = client.post("/.system/views", content=view_turtle("one", _SLICE_TEMPLATE), headers=body)
    assert first.status_code == 201
    second = client.post(
        "/.system/views", content=view_turtle("two", _SLICE_TEMPLATE), headers=body
    )
    assert second.status_code == 409
    stored = client.get("/.system/views/schedule", headers=bearer(admin_token))
    assert '"one"' in stored.text


_EVENTS = (
    b"@prefix dct: <http://purl.org/dc/terms/> .\n"
    b"@prefix cal: <http://example.org/cal#> .\n"
    b"@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .\n"
    b'<http://test.localhost/e1> dct:title "Standup" ; cal:date "2026-07-06"^^xsd:date .\n'
    b'<http://test.localhost/e2> dct:title "Review" ; cal:date "2026-07-10"^^xsd:date .\n'
    b'<http://test.localhost/e3> dct:title "Offsite" ; cal:date "2026-08-03"^^xsd:date .'
)
_SCHEDULE_TEMPLATE = (
    "PREFIX dct: <http://purl.org/dc/terms/> PREFIX cal: <http://example.org/cal#> "
    "CONSTRUCT { ?e dct:title ?t ; cal:date ?d } "
    "WHERE { ?e dct:title ?t ; cal:date ?d . FILTER (?d >= ?from && ?d <= ?to) }"
)


def test_view_parameters_are_required_unless_declared_optional(
    client: TestClient, admin_token: str
) -> None:
    """The user documentation's schedule view: both bounds return the events in the window;
    omitting a bound is refused with 422 naming it, never answered with an empty graph."""
    client.put("/events", content=_EVENTS, headers={**bearer(admin_token), **TURTLE})
    view_uri, view_id = create_view(
        client,
        admin_token,
        template=_SCHEDULE_TEMPLATE,
        params=[{"name": "from", "type": "date"}, {"name": "to", "type": "date"}],
    )
    token, _ = issue_consumer_token(client, admin_token, linked_view_uri=view_uri)

    window = client.get(
        f"/.engine/views/{view_id}",
        params={"from": "2026-07-06", "to": "2026-07-20"},
        headers=bearer(token),
    )
    assert window.status_code == 200
    assert {str(t) for t in _graph(window.text).objects(None, DCTERMS.title)} == {
        "Standup",
        "Review",
    }

    missing = client.get(
        f"/.engine/views/{view_id}", params={"to": "2026-07-20"}, headers=bearer(token)
    )
    assert missing.status_code == 422
    assert "from" in missing.json()["detail"]
