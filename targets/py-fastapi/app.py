"""FastAPI target: Starlette's form parser over python-multipart.

Starlette dispatches on Content-Type: multipart/form-data goes to
python-multipart, urlencoded to its own parser. Both are reached through
request.form(), so one call covers the matrix.
"""

import sys

sys.path.insert(0, "/lib")

from chimera_report import dumps, field, report  # noqa: E402
from fastapi import FastAPI, Request  # noqa: E402
from fastapi.responses import Response  # noqa: E402

try:
    from importlib.metadata import version

    FASTAPI_VERSION = version("fastapi")
except Exception:
    FASTAPI_VERSION = "unknown"

app = FastAPI()
TARGET = "py-fastapi"
METHODS = ["GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE"]


@app.api_route("/{path:path}", methods=METHODS)
async def echo(request: Request, path: str = ""):
    fields = []
    error = None
    body_len = 0
    try:
        body_len = len(await request.body())
        form = await request.form()
        for name, value in form.multi_items():
            if hasattr(value, "filename"):
                fields.append(
                    field(name, await value.read(), "file", filename=value.filename)
                )
            else:
                fields.append(field(name, value, "text"))
    except Exception as exc:
        error = exc

    doc = report(
        TARGET, "python", "fastapi", "python-multipart",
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
    target shares one network namespace and cannot all bind 8080. Under bridge
    networking the default is used and the port mapping does the work.
    """
    import os

    return int(os.environ.get("PORT", "8080"))


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=_port(), log_level="error")
