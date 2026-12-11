"""Deliver authorized media without exposing bucket URLs or credentials."""

from urllib.parse import quote

from starlette.responses import FileResponse, Response, StreamingResponse
from werkzeug.http import http_date, parse_date, parse_etags, parse_range_header

from .services.errors import ServiceError


class _ObjectResponse(StreamingResponse):
    def __init__(self, body, **kwargs):
        self.stream = body
        super().__init__(iter(lambda: body.read(64 * 1024), b""), **kwargs)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.stream.close()


def media_response(request, storage, media):
    key = media.key
    try:
        info = storage.stat(key)
        if (path := storage.local_path(key)) is not None:
            return FileResponse(path, media_type=media.content_type, filename=path.name,
                                content_disposition_type="inline")
        return _object_response(request, storage, media, info)
    except FileNotFoundError:
        raise ServiceError("Not found", 404) from None


def _object_response(request, storage, media, info):
    headers = {
        "Accept-Ranges": "bytes",
        "Last-Modified": http_date(info.modified),
        "Content-Disposition": f"inline; filename*=UTF-8''{quote(media.key, safe='')}",
    }
    if info.etag:
        headers["ETag"] = info.etag
        if parse_etags(request.headers.get("if-none-match")).contains_raw(info.etag):
            return Response(status_code=304, headers=headers)
    byte_range = None
    wants_range = request.headers.get("range")
    if_range = request.headers.get("if-range")
    if wants_range and (not if_range or if_range == info.etag or _date_matches(if_range, info.modified)):
        parsed = parse_range_header(wants_range)
        if parsed is None or parsed.units != "bytes":
            return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{info.size}"})
        # S3 can transfer one range per read. Return the full object for a
        # multi-range request, which browsers can consume as a normal response.
        if len(parsed.ranges) == 1:
            interval = parsed.range_for_length(info.size)
            if interval is None:
                return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{info.size}"})
            first, stop = interval
            byte_range = (first, stop - 1)
            headers["Content-Range"] = f"bytes {first}-{stop - 1}/{info.size}"

    status = 206 if byte_range else 200
    headers["Content-Length"] = str(byte_range[1] - byte_range[0] + 1 if byte_range else info.size)
    if request.method == "HEAD":
        return Response(status_code=status, media_type=media.content_type, headers=headers)
    body = storage.open(media.key, byte_range=byte_range, etag=info.etag)
    return _ObjectResponse(body, status_code=status, media_type=media.content_type, headers=headers)


def _date_matches(value, modified):
    date = parse_date(value)
    return date is not None and modified.replace(microsecond=0) <= date
