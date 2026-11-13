import re

from pydantic import BaseModel, ValidationError
from pyparsing.exceptions import ParseException
from rdflib import BNode, Graph, URIRef
from rdflib import Literal as RDFLiteral
from rdflib.namespace import RDF, XSD

from ldp_common.sparqlparse import parse_query
from ldp_common.viewmodel import ParamDecl, _value_str, is_optional
from ldp_common.vocabulary import (
    DC_description,
    DC_title,
    POD_constructTemplate,
    POD_contentTypeHint,
    POD_maxViewRetrievals,
    POD_optional,
    POD_parameter,
    POD_paramName,
    POD_paramType,
    POD_View,
    POD_viewRetrievalCount,
)


class ViewSubmission(BaseModel):
    """A view definition as extracted from a client-submitted RDF representation."""

    title: str
    description: str
    construct_template: str
    content_type_hint: str
    params: list[ParamDecl]
    max_view_retrievals: int | None


def parse_view_submission(graph: Graph) -> ViewSubmission:
    """Extract a view definition from a client-submitted RDF graph."""
    subjects = list(graph.subjects(RDF.type, POD_View))
    if len(subjects) != 1:
        raise ValueError("Body must describe exactly one pod:View resource")
    subject = subjects[0]

    title = graph.value(subject, DC_title)
    if title is None:
        raise ValueError("Missing dcterms:title")
    template = graph.value(subject, POD_constructTemplate)
    if template is None:
        raise ValueError("Missing pod:constructTemplate")
    hint = graph.value(subject, POD_contentTypeHint)

    params: list[ParamDecl] = []
    for pnode in graph.objects(subject, POD_parameter):
        flag = graph.value(pnode, POD_optional)
        if flag is not None and not (
            isinstance(flag, RDFLiteral) and isinstance(flag.toPython(), bool)
        ):
            raise ValueError(f"pod:optional must be the boolean literal true or false, got {flag}")
        try:
            params.append(
                ParamDecl.model_validate(
                    {
                        "name": _value_str(graph, pnode, POD_paramName),
                        "type": _value_str(graph, pnode, POD_paramType),
                        "optional": is_optional(graph, pnode),
                    }
                )
            )
        except ValidationError as exc:
            raise ValueError(f"Invalid parameter declaration: {exc}") from exc

    ceiling = graph.value(subject, POD_maxViewRetrievals)
    try:
        max_view_retrievals = int(str(ceiling)) if ceiling is not None else None
    except ValueError as exc:
        raise ValueError("pod:maxViewRetrievals must be an integer") from exc

    return ViewSubmission(
        title=str(title),
        description=_value_str(graph, subject, DC_description),
        construct_template=str(template),
        content_type_hint=str(hint) if hint is not None else "text/turtle",
        params=params,
        max_view_retrievals=max_view_retrievals,
    )


def validate_construct_template(template: str) -> None:
    """Raise ValueError unless *template* is syntactically valid SPARQL CONSTRUCT.

    A view template may not carry a ``FROM`` / ``FROM NAMED`` dataset clause: view queries
    always run in the engine-controlled data scope, and a dataset clause naming the engine
    state graph would otherwise let a view read token hashes and policies. Scope is the
    engine's to set, never the template author's.
    """
    try:
        parsed = parse_query(template)
    except ParseException as exc:
        raise ValueError(f"Invalid SPARQL syntax: {exc}") from exc
    # parsed[1] is rdflib's dynamic CompValue; its query-type marker lives on .name.
    query_type = getattr(parsed[1], "name", None)
    if query_type != "ConstructQuery":
        raise ValueError(f"Template must be a CONSTRUCT query, got {query_type!r}")
    if getattr(parsed[1], "datasetClause", None):
        raise ValueError("Template must not carry a FROM / FROM NAMED dataset clause")


def check_params_against_template(template: str, decls: list[ParamDecl]) -> None:
    """Raise ValueError unless every declared parameter can be bound into *template*."""
    if decls and "template" not in parse_query(template)[1]:
        raise ValueError(
            "A parameterized view must use the explicit CONSTRUCT { ... } WHERE { ... } "
            "form, not the CONSTRUCT WHERE { ... } shorthand"
        )
    template_vars = set(re.findall(r"\?(\w+)", template))
    for decl in decls:
        if decl.name not in template_vars:
            raise ValueError(f"Declared parameter {decl.name!r} does not appear in the template")


def to_view_graph(
    uri: str,
    title: str,
    description: str,
    template: str,
    ct_hint: str,
    params: list[ParamDecl],
    max_view_retrievals: int | None = None,
) -> Graph:
    """Serialize a view definition into an rdflib Graph ready for ``write_system``."""
    graph = Graph()
    subject = URIRef(uri)
    graph.add((subject, RDF.type, POD_View))
    graph.add((subject, DC_title, RDFLiteral(title, datatype=XSD.string)))
    graph.add((subject, DC_description, RDFLiteral(description, datatype=XSD.string)))
    graph.add((subject, POD_constructTemplate, RDFLiteral(template, datatype=XSD.string)))
    graph.add((subject, POD_contentTypeHint, RDFLiteral(ct_hint, datatype=XSD.string)))
    # Mutable per-view delivery state seeded at creation so enforcement can bump it in place.
    graph.add((subject, POD_viewRetrievalCount, RDFLiteral(0, datatype=XSD.integer)))
    if max_view_retrievals is not None:
        graph.add(
            (subject, POD_maxViewRetrievals, RDFLiteral(max_view_retrievals, datatype=XSD.integer))
        )
    for param in params:
        pnode = BNode()
        graph.add((subject, POD_parameter, pnode))
        graph.add((pnode, POD_paramName, RDFLiteral(param.name, datatype=XSD.string)))
        graph.add((pnode, POD_paramType, RDFLiteral(param.type, datatype=XSD.string)))
        graph.add((pnode, POD_optional, RDFLiteral(param.optional, datatype=XSD.boolean)))
    return graph
