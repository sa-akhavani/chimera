# Adding a target

The fleet is 20 servers; the contract is what makes them comparable. Read
`targets/_contract/README.md` for the invariants — especially that a target
**always answers 200 with a report**, and that **field order is the parser's
order**.

## Steps

1. **Pick the next free port** and add an entry to `targets/targets.yaml`:

   ```yaml
   - name: py-sanic
     port: 10021
     host: 127.0.0.1
     lang: python
     framework: sanic
     parser: sanic-forms
   ```

   `parser` is the real unit of comparison. Several frameworks share one (`go-gin`
   and `go-nethttp` both land in `mime/multipart`); a split between two targets
   with the same parser is framework glue, a split across parsers is a parser
   finding. The oracle does not distinguish them — a human reading the report
   must, and this field is how.

2. **Create `targets/<name>/`** with a Dockerfile and the server. Build context
   is `targets/`, so a Dockerfile can `COPY _lib/py /lib` for the shared report
   helper. Listen on `PORT` (default 8080) — the fleet must work under host
   networking, where every target shares one namespace.

3. **Add a service to `targets/compose.yaml`** and a matching stanza to
   `targets/compose.host.yaml`. Both are generated from `targets.yaml` by the
   same shape; keep them in step.

4. **Verify**: `make check`. It sends one unambiguously valid multipart request
   and insists every target recovers the canary and reports a conforming
   document. A target that fails this gate is broken — and the gate exists so a
   harness bug never gets published as a finding.

## Choosing what to add

The fleet's value is **parser diversity**, not framework count. Before adding,
ask what parser it brings that is not already represented:

Currently covered: `werkzeug.formparser`, `django.http.multipartparser`,
`python-multipart`, `aiohttp.multipart`, `tornado.httputil`, `busboy`,
`formidable`, `pez`, `mime/multipart`, `fasthttp`, `actix-multipart`, `multer`,
`tomcat-fileupload`, `netty-HttpPostRequestDecoder`, `rack-multipart`,
`actiondispatch`, `php-src-rfc1867`, `kestrel-MultipartReader`.

Worth adding next, roughly in order of what they would reveal:

- **A bare parser harness** — `busboy`, `python-multipart` or
  `commons-fileupload` invoked directly, with no framework. Separates parser
  bugs from framework glue, which the current fleet can only infer.
- **A reverse proxy in front of an existing target** — nginx, HAProxy, Envoy.
  This is where the smuggling angle lives: the interesting question stops being
  "do two parsers disagree" and becomes "do a proxy and its origin disagree",
  which is T-Reqs' original territory reached from the body-parsing side.
- **A CDN or WAF body inspector**, if a lab instance is available.
- **Another independent HTTP/1.1 codec**: `h2o`, `lighttpd`, `Jetty`
  (distinct from Tomcat), `Undertow`.

Adding a tenth framework over the same `mime/multipart` adds containers, not
information.
