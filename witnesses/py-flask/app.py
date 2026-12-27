"""Flask witness: Werkzeug's form parser.

Werkzeug parses the body lazily on first access to request.form / request.files,
so the try/except has to wrap the access, not the request.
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
from flask import Flask, Response, request  # noqa: E402

try:
    from importlib.metadata import version

    FLASK_VERSION = version("flask")
except Exception:
    FLASK_VERSION = "unknown"

app = Flask(__name__)
WITNESS = "py-flask"


@app.route("/", defaults={"path": ""}, methods=["GET", "HEAD", "POST", "PUT", "DELETE",
                                                "PATCH", "OPTIONS", "TRACE"])
@app.route("/<path:path>", methods=["GET", "HEAD", "POST", "PUT", "DELETE",
                                    "PATCH", "OPTIONS", "TRACE"])
def echo(path):
    fields = []
    error = None
    body_len = 0
    kind = body_kind(request.headers.get("Content-Type"))
    parser = "werkzeug.formparser"

    try:
        raw = request.get_data(cache=True)
        body_len = len(raw)

        if kind in ("multipart", "urlencoded", "other"):
            # MultiDict preserves insertion order, so items() is the parser's order.
            for name, value in request.form.items(multi=True):
                fields.append(field(name, value, "text"))
            for name, storage in request.files.items(multi=True):
                fields.append(
                    field(name, storage.read(), "file", filename=storage.filename)
                )
        elif kind == "json":
            # Flask's own JSON path: it gates on Content-Type and wraps the
            # stdlib decoder with its own error type, which is the part that
            # differs between frameworks.
            parser = "flask-get_json/" + JSON_PARSER
            doc = request.get_json(force=False, silent=False)
            if isinstance(doc, dict):
                for name, value in doc.items():
                    fields.append(field(name, value, "text"))
        elif kind == "xml":
            parser = XML_PARSER
            fields, xml_error = fields_from_xml(raw)
            error = xml_error
    except Exception as exc:  # the parser refused the body
        error = exc

    doc = report(
        WITNESS, "python", "flask", parser,
        framework_version=FLASK_VERSION,
        request_id=request.headers.get("X-Chimera-Id", ""),
        method=request.method,
        path=request.path,
        content_type=request.headers.get("Content-Type"),
        body_len=body_len,
        fields=fields,
        parse_error=error,
    )
    return Response(dumps(doc), status=200, mimetype="application/json")


def _port() -> int:
    """Listen port.

    Configurable so the fleet also runs under host networking, where every
    witness shares one network namespace and cannot all bind 8080. Under bridge
    networking the default is used and the port mapping does the work.
    """
    import os

    return int(os.environ.get("PORT", "8080"))


if __name__ == "__main__":
    from werkzeug.serving import run_simple

    run_simple("0.0.0.0", _port(), app, threaded=True)
