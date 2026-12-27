"""Django witness: django.http.multipartparser.

Django is configured inline rather than as a project: the experiment is the
parser, and a settings package would add nothing but files. ALLOWED_HOSTS is
"*" on purpose -- the fuzzer mutates the Host header, and Django's host
validation would otherwise reject before the body parser ever runs.
"""

import sys

sys.path.insert(0, "/lib")

import django  # noqa: E402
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
from django.conf import settings  # noqa: E402

settings.configure(
    DEBUG=False,
    SECRET_KEY="chimera-not-a-secret",
    ALLOWED_HOSTS=["*"],
    ROOT_URLCONF=__name__,
    MIDDLEWARE=[],
    DATABASES={},
    # Keep everything in memory: a file part written to disk would make the
    # parser's behaviour depend on the container filesystem.
    FILE_UPLOAD_HANDLERS=["django.core.files.uploadhandler.MemoryFileUploadHandler"],
    FILE_UPLOAD_MAX_MEMORY_SIZE=10 * 1024 * 1024,
    DATA_UPLOAD_MAX_MEMORY_SIZE=10 * 1024 * 1024,
    DATA_UPLOAD_MAX_NUMBER_FIELDS=None,
)
django.setup()

from django.http import HttpResponse  # noqa: E402
from django.urls import re_path  # noqa: E402

WITNESS = "py-django"


def echo(request, path=""):
    fields = []
    error = None
    body_len = 0
    kind = body_kind(request.META.get("CONTENT_TYPE"))
    parser = "django.http.multipartparser"

    try:
        raw = request.body
        body_len = len(raw)

        if kind in ("multipart", "urlencoded", "other"):
            for name in request.POST:
                for value in request.POST.getlist(name):
                    fields.append(field(name, value, "text"))
            for name in request.FILES:
                for uploaded in request.FILES.getlist(name):
                    fields.append(
                        field(name, uploaded.read(), "file", filename=uploaded.name)
                    )
        elif kind == "json":
            # Django has no JSON body parser outside DRF; a plain Django view
            # reaches for the stdlib module, so that is what is measured.
            parser = JSON_PARSER
            fields, error = fields_from_json(raw)
        elif kind == "xml":
            parser = XML_PARSER
            fields, error = fields_from_xml(raw)
    except Exception as exc:
        error = exc

    doc = report(
        WITNESS, "python", "django", parser,
        framework_version=django.get_version(),
        request_id=request.META.get("HTTP_X_CHIMERA_ID", ""),
        method=request.method or "",
        path=request.path,
        content_type=request.META.get("CONTENT_TYPE"),
        body_len=body_len,
        fields=fields,
        parse_error=error,
    )
    return HttpResponse(dumps(doc), status=200, content_type="application/json")


urlpatterns = [re_path(r"^.*$", echo)]

def _port() -> int:
    """Listen port.

    Configurable so the fleet also runs under host networking, where every
    witness shares one network namespace and cannot all bind 8080. Under bridge
    networking the default is used and the port mapping does the work.
    """
    import os

    return int(os.environ.get("PORT", "8080"))


if __name__ == "__main__":
    from django.core.handlers.wsgi import WSGIHandler
    from werkzeug.serving import run_simple

    run_simple("0.0.0.0", _port(), WSGIHandler(), threaded=True)
