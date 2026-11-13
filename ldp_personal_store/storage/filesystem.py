"""Filesystem-backed :class:`StorageBackend` over an in-memory rdflib dataset."""

import os
import re
import threading
from collections.abc import Callable, Generator
from pathlib import Path

from rdflib import Dataset, Graph, Literal, URIRef
from rdflib.graph import ReadOnlyGraphAggregate
from rdflib.namespace import RDF
from rdflib.query import Result

from ldp_common.sparqlparse import SPARQL_PARSER_LOCK
from ldp_common.vocabulary import DC_format, LDP_NonRDFSource
from ldp_personal_store.storage.backend import (
    BinaryNameConflict,
    NotABinaryResource,
    PathOutsideRoot,
    ResourceNotFound,
    StorageError,
)
from ldp_personal_store.storage.system import (
    SYSTEM_SEGMENT,
    assert_public_uri,
    ensure_system_subtree,
)

_IRI_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")

RDF_SUFFIX = ".ttl"
SIDECAR_SUFFIX = ".meta.ttl"


def _to_term(value: str, datatype: str | None = None) -> URIRef | Literal:
    if datatype is not None:
        return Literal(value, datatype=URIRef(datatype))
    if _IRI_SCHEME.match(value):
        return URIRef(value)
    return Literal(value)


def _uri_to_rdf_path(uri: str, storage_root: Path, base_uri: str) -> Path:
    relative = uri.removeprefix(base_uri)
    return storage_root / f"{relative}{RDF_SUFFIX}"


def _uri_to_bin_path(uri: str, storage_root: Path, base_uri: str) -> Path:
    relative = uri.removeprefix(base_uri)
    return storage_root / relative


def _path_to_uri(path: Path, storage_root: Path, base_uri: str) -> str:
    # as_posix keeps URIs slash-separated regardless of the host OS path separator.
    segment = path.relative_to(storage_root).as_posix().removesuffix(RDF_SUFFIX)
    return base_uri + segment


def _guard_within_root(candidate: Path, storage_root: Path, uri: str) -> Path:
    """Resolve *candidate* and reject any path escaping *storage_root*."""
    resolved = candidate.resolve()
    if not resolved.is_relative_to(storage_root.resolve()):
        raise PathOutsideRoot(f"URI maps outside storage root: {uri!r}")
    return resolved


def _atomic_write(path: Path, data: bytes) -> None:
    """Replace *path* with *data* so that a crash leaves either the old or the new file.

    The bytes go to a sibling temporary file that is fsynced and then renamed over
    the target; ``os.replace`` is atomic within one directory on POSIX and Windows.
    The temporary name ends in ``.tmp``, never ``.ttl``, so the boot walk cannot
    load a leftover from an interrupted write.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp")
    try:
        with tmp.open("wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _is_binary_body(path: Path) -> bool:
    """A file holds a binary's raw bytes iff its ``.meta.ttl`` sidecar exists beside it.

    This is what tells a stored binary apart from an RDF document, a sidecar, or a
    leftover temporary file, both in the boot walk and when serving bytes.
    """
    return path.with_name(path.name + SIDECAR_SUFFIX).is_file()


def _load_on_boot(context: Graph, path: Path, uri: str) -> None:
    try:
        context.parse(data=path.read_text(encoding="utf-8"), format="turtle", publicID=uri)
    except Exception as exc:
        raise StorageError(
            f"Cannot load {path}: not a valid Turtle document ({exc}). "
            "Fix or remove the file, then restart the pod."
        ) from exc


def _materialise(result: Result) -> None:
    """Evaluate *result* fully so no caller walks the dataset after the lock is released.

    rdflib evaluates SELECT lazily: its rows are a generator over the live dataset
    that would otherwise run in the caller, outside the lock, racing concurrent
    writes. Reading ``bindings`` drains it into a list. CONSTRUCT and DESCRIBE
    already build a fresh graph during evaluation, and ASK yields a boolean.
    """
    if result.type == "SELECT":
        _ = result.bindings


class FilesystemBackend:
    def __init__(self, storage_root: Path, base_uri: str) -> None:
        self._storage_root = storage_root
        self._base_uri = base_uri
        self._system_prefix = base_uri.rstrip("/") + "/" + SYSTEM_SEGMENT + "/"
        # The Dataset is not thread-safe
        self._lock = threading.RLock()
        # default_union makes queries see the union of all named graphs, so a
        # plain `?s ?p ?o` pattern reaches every resource without a GRAPH wrapper.
        self._graph = Dataset(default_union=True)
        storage_root.mkdir(parents=True, exist_ok=True)
        ensure_system_subtree(storage_root)
        with self._lock:
            for path in storage_root.rglob("*" + RDF_SUFFIX):
                if _is_binary_body(path):
                    continue
                uri = _path_to_uri(path, storage_root, base_uri)
                _load_on_boot(self._graph.graph(URIRef(uri)), path, uri)

    def read(self, uri: str) -> Graph:
        path = _guard_within_root(
            _uri_to_rdf_path(uri, self._storage_root, self._base_uri), self._storage_root, uri
        )
        result = Graph()
        with self._lock:
            if not path.exists():
                raise ResourceNotFound(uri)
            for triple in self._graph.graph(URIRef(uri)):
                result.add(triple)
        return result

    def write(self, uri: str, graph: Graph) -> None:
        assert_public_uri(uri, self._base_uri)
        self.write_system(uri, graph)

    def write_system(self, uri: str, graph: Graph) -> None:
        path = _guard_within_root(
            _uri_to_rdf_path(uri, self._storage_root, self._base_uri), self._storage_root, uri
        )
        serialized = graph.serialize(format="turtle")
        with self._lock:
            _atomic_write(path, serialized.encode("utf-8"))
            self._graph.remove_graph(self._graph.graph(URIRef(uri)))
            self._graph.graph(URIRef(uri)).parse(data=serialized, format="turtle", publicID=uri)

    def create_system(self, uri: str, graph: Graph) -> bool:
        path = _guard_within_root(
            _uri_to_rdf_path(uri, self._storage_root, self._base_uri), self._storage_root, uri
        )
        with self._lock:
            if path.exists():
                return False
            self.write_system(uri, graph)
            return True

    def write_binary(self, uri: str, data: bytes, content_type: str) -> None:
        assert_public_uri(uri, self._base_uri)
        if uri.endswith(RDF_SUFFIX):
            # On disk the bytes would sit at the very path that stores the RDF
            # resource named without the suffix, and the boot walk could not tell them apart.
            raise BinaryNameConflict(f"A binary resource name must not end in {RDF_SUFFIX!r}")
        bin_path = _guard_within_root(
            _uri_to_bin_path(uri, self._storage_root, self._base_uri), self._storage_root, uri
        )
        subject = URIRef(uri)
        meta = Graph()
        meta.add((subject, RDF.type, LDP_NonRDFSource))
        meta.add((subject, DC_format, Literal(content_type)))
        serialized = meta.serialize(format="turtle")
        meta_path = Path(f"{bin_path}{SIDECAR_SUFFIX}")
        description = URIRef(f"{uri}.meta")
        with self._lock:
            # Raw bytes live only on disk; the graph holds the metadata sidecar.
            _atomic_write(bin_path, data)
            _atomic_write(meta_path, serialized.encode("utf-8"))
            self._graph.remove_graph(self._graph.graph(description))
            self._graph.graph(description).parse(data=serialized, format="turtle", publicID=uri)

    def delete(self, uri: str) -> None:
        assert_public_uri(uri, self._base_uri)
        self.delete_system(uri)

    def delete_system(self, uri: str) -> None:
        rdf_path = _guard_within_root(
            _uri_to_rdf_path(uri, self._storage_root, self._base_uri), self._storage_root, uri
        )
        bin_path = _guard_within_root(
            _uri_to_bin_path(uri, self._storage_root, self._base_uri), self._storage_root, uri
        )
        meta_path = Path(f"{bin_path}{SIDECAR_SUFFIX}")
        with self._lock:
            if rdf_path.exists():
                rdf_path.unlink()
                self._graph.remove_graph(self._graph.graph(URIRef(uri)))
            elif bin_path.exists():
                # Deleting an LDP-NR also removes its description resource, whose
                # named graph is keyed at "{uri}.meta".
                bin_path.unlink()
                meta_path.unlink(missing_ok=True)
                self._graph.remove_graph(self._graph.graph(URIRef(f"{uri}.meta")))
            else:
                raise ResourceNotFound(uri)

    def replace_if_unchanged(
        self,
        uri: str,
        graph: Graph,
        expected_etag: str,
        etag_of: Callable[[Graph], str],
    ) -> bool:
        rdf_path = _guard_within_root(
            _uri_to_rdf_path(uri, self._storage_root, self._base_uri), self._storage_root, uri
        )
        subject = URIRef(uri)
        # One lock hold spans the read, the ETag comparison, and the write, so a
        # concurrent delivery bumping the same counter cannot slip in between and be lost.
        with self._lock:
            if not rdf_path.exists():
                return False
            current = Graph()
            for triple in self._graph.graph(subject):
                current.add(triple)
            if etag_of(current) != expected_etag:
                return False
            self.write_system(uri, graph)
            return True

    def stream_binary(self, uri: str, chunk_size: int = 65536) -> Generator[bytes]:
        bin_path = _guard_within_root(
            _uri_to_bin_path(uri, self._storage_root, self._base_uri), self._storage_root, uri
        )
        if not bin_path.is_file() or not _is_binary_body(bin_path):
            rdf_path = _uri_to_rdf_path(uri, self._storage_root, self._base_uri)
            if rdf_path.exists():
                raise NotABinaryResource(uri)
            raise ResourceNotFound(uri)
        # Stream lazily so large files never load fully into memory
        with bin_path.open("rb") as f:
            while chunk := f.read(chunk_size):
                yield chunk

    def query(
        self,
        sparql: str,
        init_bindings: dict[str, str] | None = None,
        include_system: bool = False,
        init_binding_types: dict[str, str] | None = None,
    ) -> Result:
        bindings = None
        if init_bindings is not None:
            types = init_binding_types or {}
            bindings = {
                var: _to_term(value, types.get(var)) for var, value in init_bindings.items()
            }
        # The Dataset was built with default_union, so a plain `?s ?p ?o` pattern
        # sees every resource without a GRAPH wrapper. rdflib parses the query text
        # inside query(), hence the parser lock as well.
        with self._lock, SPARQL_PARSER_LOCK:
            if include_system:
                result = self._graph.query(sparql, initBindings=bindings)
            else:
                public = [
                    graph
                    for graph in self._graph.graphs()
                    if not str(graph.identifier).startswith(self._system_prefix)
                ]
                scope: Graph = ReadOnlyGraphAggregate(public) if public else Graph()
                result = scope.query(sparql, initBindings=bindings)
            _materialise(result)
            return result
