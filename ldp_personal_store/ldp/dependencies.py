"""FastAPI dependencies and helpers shared by the storage server's HTTP routers."""

from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import Response

from ldp_personal_store.storage.backend import (
    BinaryNameConflict,
    NotABinaryResource,
    PathOutsideRoot,
    PrefixViolation,
    ResourceNotFound,
    StorageBackend,
    StorageError,
)


def http_error(exc: StorageError) -> HTTPException:
    """Translate a storage-layer exception into its HTTP equivalent."""
    if isinstance(exc, ResourceNotFound):
        return HTTPException(status_code=404)
    if isinstance(exc, PrefixViolation):
        return HTTPException(status_code=403)
    if isinstance(exc, NotABinaryResource):
        return HTTPException(status_code=409)
    if isinstance(exc, BinaryNameConflict):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, PathOutsideRoot):
        return HTTPException(status_code=400, detail="The path escapes the pod's storage root")
    return HTTPException(status_code=500)


def add_storage_error_handler(app: FastAPI) -> None:
    """Answer any storage error a route did not translate itself with its HTTP status.

    Without it, an unexpected one, such as a path that escapes the storage root,
    would surface as a 500 instead of the client error it is.
    """

    @app.exception_handler(StorageError)
    async def storage_error(request: Request, exc: StorageError) -> Response:
        return await http_exception_handler(request, http_error(exc))


def get_backend(request: Request) -> StorageBackend:
    return request.app.state.backend


async def get_raw_body(request: Request) -> bytes:
    return await request.body()


BackendDep = Annotated[StorageBackend, Depends(get_backend)]
RawBodyDep = Annotated[bytes, Depends(get_raw_body)]
