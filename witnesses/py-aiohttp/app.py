"""aiohttp witness: aiohttp.multipart.

aiohttp's post() handles urlencoded; multipart goes through its own reader.
Using post() for both keeps the framework's own dispatch in the loop rather
than second-guessing it.
"""

import sys

sys.path.insert(0, "/lib")

from aiohttp import web  # noqa: E402
from chimera_report import (  # noqa: E402
    JSON_PARSER,
    XML_PARSER,
    body_kind,
    dumps,
    field,
    fields_from_json,
    fields_from_xml,
    report,
)

try:
    from importlib.metadata import version

    AIOHTTP_VERSION = version("aiohttp")
except Exception:
    AIOHTTP_VERSION = "unknown"

WITNESS = "py-aiohttp"


async def echo(request: web.Request) -> web.Response:
    fields = []
    error = None
    body_len = 0
    kind = body_kind(request.headers.get("Content-Type"))
    parser = "aiohttp.multipart"

    try:
        if kind in ("multipart", "urlencoded", "other"):
            # post() FIRST. aiohttp's multipart reader consumes the request
            # stream, and read() leaves it at EOF -- calling read() first makes
            # the parser report "could not find starting boundary" for every
            # single request, which looks exactly like a strict parser rather
            # than a harness bug.
            data = await request.post()
            body_len = request.content_length or 0
            for name, value in data.items():
                if hasattr(value, "filename"):
                    fields.append(
                        field(name, value.file.read(), "file", filename=value.filename)
                    )
                else:
                    fields.append(field(name, value, "text"))
        elif kind == "json":
            # aiohttp's own json(), which checks the content type before
            # handing the bytes to the stdlib decoder.
            parser = "aiohttp-json/" + JSON_PARSER
            raw = await request.read()
            body_len = len(raw)
            doc = await request.json()
            if isinstance(doc, dict):
                for name, value in doc.items():
                    fields.append(field(name, value, "text"))
        elif kind == "xml":
            parser = XML_PARSER
            raw = await request.read()
            body_len = len(raw)
            fields, error = fields_from_xml(raw)
    except Exception as exc:
        error = exc

    doc = report(
        WITNESS, "python", "aiohttp", parser,
        framework_version=AIOHTTP_VERSION,
        request_id=request.headers.get("X-Chimera-Id", ""),
        method=request.method,
        path=request.path,
        content_type=request.headers.get("Content-Type"),
        body_len=body_len,
        fields=fields,
        parse_error=error,
    )
    return web.Response(body=dumps(doc), status=200, content_type="application/json")


app = web.Application()
app.router.add_route("*", "/{path:.*}", echo)

def _port() -> int:
    """Listen port.

    Configurable so the fleet also runs under host networking, where every
    witness shares one network namespace and cannot all bind 8080. Under bridge
    networking the default is used and the port mapping does the work.
    """
    import os

    return int(os.environ.get("PORT", "8080"))


if __name__ == "__main__":
    web.run_app(app, host="0.0.0.0", port=_port(), print=None, access_log=None)
