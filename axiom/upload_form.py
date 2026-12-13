"""Bound request bodies and require a complete multipart form before staging files."""

from contextlib import aclosing, asynccontextmanager

from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge
from werkzeug.http import parse_options_header

_PART_BYTES = 16 * 1024
_FIELDS = 8
_FORM_OVERHEAD = (_FIELDS + 1) * _PART_BYTES


async def limited_body(request, limit):
    declared = request.headers.get("Content-Length")
    expected = None
    if declared is not None:
        try:
            expected = int(declared)
        except ValueError:
            raise BadRequest("Invalid Content-Length.") from None
        if expected < 0:
            raise BadRequest("Invalid Content-Length.")
        if limit is not None and expected > limit:
            raise RequestEntityTooLarge()

    received = 0
    try:
        async for chunk in request.stream():
            received += len(chunk)
            if limit is not None and received > limit:
                raise RequestEntityTooLarge()
            yield chunk
    except ClientDisconnect:
        raise BadRequest("The request ended before the body was complete.") from None
    if expected is not None and received != expected:
        raise BadRequest("The request body does not match Content-Length.")


class UploadFormParser(MultiPartParser):
    def __init__(self, headers, stream, max_file_size):
        super().__init__(headers, stream, max_files=1, max_fields=_FIELDS, max_part_size=_PART_BYTES)
        self.max_file_size = max_file_size
        self.file_bytes = 0
        self.complete = False

    def on_part_begin(self):
        self.file_bytes = 0
        super().on_part_begin()

    def on_part_data(self, data, start, end):
        if self._current_part.file is not None:
            self.file_bytes += end - start
            if self.file_bytes > self.max_file_size:
                raise RequestEntityTooLarge("The file exceeds this upload limit.")
        super().on_part_data(data, start, end)

    def on_end(self):
        self.complete = True
        super().on_end()

    async def parse(self):
        form = await super().parse()
        if not self.complete:
            # The upstream parser cleans up when it raises. Its current finalize()
            # can return a partially completed form, including unreturned open files.
            for file in self._files_to_close_on_error:
                file.close()
            raise MultiPartException("Incomplete multipart form.")
        return form


@asynccontextmanager
async def multipart_form(request, body_limit, file_limit):
    media_type, options = parse_options_header(request.headers.get("Content-Type", ""))
    if media_type.lower() != "multipart/form-data":
        yield None
        return
    boundary = options.get("boundary", "")
    if not 1 <= len(boundary) <= 70 or not boundary.isascii():
        raise BadRequest("Invalid multipart boundary.")
    limit = file_limit + _FORM_OVERHEAD
    if body_limit is not None:
        limit = min(limit, body_limit)
    async with aclosing(limited_body(request, limit)) as stream:
        try:
            form = await UploadFormParser(request.headers, stream, file_limit).parse()
        except MultiPartException:
            raise BadRequest("Invalid upload form.") from None
    try:
        yield form
    finally:
        await form.close()
