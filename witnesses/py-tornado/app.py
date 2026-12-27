"""Tornado witness: tornado.httputil.parse_body_arguments.

Tornado parses the body into request.body_arguments / request.files during
request setup, so a parse failure surfaces before the handler. It is re-run
explicitly here so the error is attributable rather than swallowed.
"""

import sys

sys.path.insert(0, "/lib")

import tornado.httputil  # noqa: E402
import tornado.ioloop  # noqa: E402
import tornado.web  # noqa: E402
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

WITNESS = "py-tornado"


class EchoHandler(tornado.web.RequestHandler):
    SUPPORTED_METHODS = ("GET", "HEAD", "POST", "PUT", "DELETE", "PATCH",
                         "OPTIONS", "TRACE")

    def _echo(self):
        fields = []
        error = None
        body = self.request.body or b""
        content_type = self.request.headers.get("Content-Type", "")

        kind = body_kind(content_type)
        parser = "tornado.httputil"

        try:
            if kind in ("multipart", "urlencoded", "other"):
                arguments: dict = {}
                files: dict = {}
                tornado.httputil.parse_body_arguments(
                    content_type, body, arguments, files
                )
                for name, values in arguments.items():
                    for value in values:
                        fields.append(field(name, value, "text"))
                for name, infos in files.items():
                    for info in infos:
                        fields.append(
                            field(name, info["body"], "file",
                                  filename=info.get("filename"))
                        )
            elif kind == "json":
                # Tornado ships no JSON body parser; a handler calls the stdlib
                # module, so that is the path measured here.
                parser = JSON_PARSER
                fields, error = fields_from_json(body)
            elif kind == "xml":
                parser = XML_PARSER
                fields, error = fields_from_xml(body)
        except Exception as exc:
            error = exc

        doc = report(
            WITNESS, "python", "tornado", parser,
            framework_version=getattr(tornado, "version", "unknown"),
            request_id=self.request.headers.get("X-Chimera-Id", ""),
            method=self.request.method or "",
            path=self.request.path or "",
            content_type=content_type or None,
            body_len=len(body),
            fields=fields,
            parse_error=error,
        )
        self.set_header("Content-Type", "application/json")
        self.set_status(200)
        self.finish(dumps(doc))

    get = post = put = delete = patch = options = head = _echo

    def write_error(self, status_code, **kwargs):
        # Tornado's own 4xx would read as reject_server; report instead.
        doc = report(
            WITNESS, "python", "tornado", "tornado.httputil",
            method=self.request.method or "",
            path=self.request.path or "",
            parse_error=f"tornado refused the request: HTTP {status_code}",
        )
        self.set_header("Content-Type", "application/json")
        self.set_status(200)
        self.finish(dumps(doc))


def make_app():
    return tornado.web.Application([(r"/.*", EchoHandler)])


def _port() -> int:
    """Listen port.

    Configurable so the fleet also runs under host networking, where every
    witness shares one network namespace and cannot all bind 8080. Under bridge
    networking the default is used and the port mapping does the work.
    """
    import os

    return int(os.environ.get("PORT", "8080"))


if __name__ == "__main__":
    make_app().listen(_port(), address="0.0.0.0")
    tornado.ioloop.IOLoop.current().start()
