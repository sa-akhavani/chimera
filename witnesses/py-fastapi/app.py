"""FastAPI witness: Starlette's form parser over python-multipart.

Starlette dispatches on Content-Type: multipart/form-data goes to
python-multipart, urlencoded to its own parser. Both are reached through
request.form(), so one call covers the matrix.
"""

import sys

sys.path.insert(0, "/lib")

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
from fastapi import FastAPI, Request  # noqa: E402
from fastapi.responses import Response  # noqa: E402

try:
    from importlib.metadata import version

    FASTAPI_VERSION = version("fastapi")
except Exception:
    FASTAPI_VERSION = "unknown"

app = FastAPI()
WITNESS = "py-fastapi"
METHODS = ["GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE"]


@app.api_route("/{path:path}", methods=METHODS)
async def echo(request: Request, path: str = ""):
    fields = []
    error = None
    body_len = 0
    kind = body_kind(request.headers.get("content-type"))
    parser = "python-multipart"

    try:
        raw = await request.body()
        body_len = len(raw)

        if kind in ("multipart", "urlencoded", "other"):
            form = await request.form()
            for name, value in form.multi_items():
                if hasattr(value, "filename"):
                    fields.append(
                        field(name, await value.read(), "file", filename=value.filename)
                    )
                else:
                    fields.append(field(name, value, "text"))
        elif kind == "json":
            # Starlette's own JSON path, which gates on content type and raises
            # its own error type around the stdlib decoder.
            parser = "starlette-json/" + JSON_PARSER
            doc = await request.json()
            if isinstance(doc, dict):
                for name, value in doc.items():
                    fields.append(field(name, value, "text"))
        elif kind == "xml":
            parser = XML_PARSER
            fields, error = fields_from_xml(raw)
    except Exception as exc:
        error = exc

    doc = report(
        WITNESS, "python", "fastapi", parser,
        framework_version=FASTAPI_VERSION,
        request_id=request.headers.get("x-chimera-id", ""),
        method=request.method,
        path=request.url.path,
        content_type=request.headers.get("content-type"),
        body_len=body_len,
        fields=fields,
        parse_error=error,
    )
    return Response(content=dumps(doc), status_code=200, media_type="application/json")


def _port() -> int:
    """Listen port.

    Configurable so the fleet also runs under host networking, where every
    witness shares one network namespace and cannot all bind 8080. Under bridge
    networking the default is used and the port mapping does the work.
    """
    import os

    return int(os.environ.get("PORT", "8080"))


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=_port(), log_level="error")
