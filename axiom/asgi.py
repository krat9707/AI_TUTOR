"""Opt-in ASGI entry point with native probes and a Flask compatibility mount."""

from contextlib import asynccontextmanager
from io import RawIOBase

from a2wsgi import WSGIMiddleware
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.sansio.utils import get_host

from . import create_app
from .health import database_ready
from .security import security_headers


class _StreamingInput(RawIOBase):
    """Check for overflow without buffering an entire lengthless request."""

    def __init__(self, stream, limit):
        super().__init__()
        self.stream = stream
        self.remaining = limit

    def readable(self):
        return True

    def readinto(self, buffer):
        if not buffer:
            return 0
        size = min(len(buffer), self.remaining)
        # Confirm EOF at the limit instead of handing Flask a truncated body.
        read_size = size
        if size == self.remaining:
            read_size += 1
        data = self.stream.read(read_size)
        if len(data) > size:
            raise RequestEntityTooLarge()
        buffer[:len(data)] = data
        self.remaining -= len(data)
        return len(data)


def create_asgi_app(config=None):
    return asgi_from_flask(create_app(config))


def asgi_from_flask(flask_app):
    database = flask_app.extensions["axiom_database"]
    hosts = flask_app.config["AXIOM_TRUSTED_HOSTS"]
    headers = security_headers(flask_app.config["AXIOM_ENV"] == "production")
    max_body_size = flask_app.config["MAX_CONTENT_LENGTH"]

    def wsgi_app(environ, start_response):
        if not environ.get("CONTENT_LENGTH"):
            # ASGI signals the end of the stream even when Content-Length is absent.
            environ["wsgi.input_terminated"] = True
            if max_body_size is not None:
                environ["wsgi.input"] = _StreamingInput(environ["wsgi.input"], max_body_size)
        return flask_app.wsgi_app(environ, start_response)

    bridge = WSGIMiddleware(wsgi_app)

    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            await run_in_threadpool(bridge.executor.shutdown)
            await run_in_threadpool(database.close)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None,
                  redirect_slashes=False, lifespan=lifespan)

    def probe(request: Request, *, check_database=False):
        host_fields = request.headers.getlist("host")
        host_header = ",".join(host_fields) if host_fields else None
        host = get_host(request.scope["scheme"], host_header, request.scope.get("server"))
        if hosts and host.lower() not in hosts:
            return JSONResponse({"error": "Untrusted host"}, status_code=400, headers=headers)
        if not check_database:
            return JSONResponse({"status": "ok"}, headers=headers)
        if database_ready(database.engine):
            return JSONResponse({"status": "ready"}, headers=headers)
        return JSONResponse({"status": "unavailable"}, status_code=503, headers=headers)

    @app.api_route("/health/live", methods=["GET", "HEAD"])
    def live(request: Request):
        return probe(request)

    @app.api_route("/health/ready", methods=["GET", "HEAD"])
    def ready(request: Request):
        return probe(request, check_database=True)

    app.mount("/", bridge)
    return app
