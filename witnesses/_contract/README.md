# The witness contract

Twenty servers, eight languages, one response shape. Everything the oracle knows
comes through this contract, so the invariants below are not style preferences —
breaking one silently corrupts results rather than failing a run.

## Invariants

**1. Always answer 200 with a report, whatever the parser did.**
A framework that returns its own 400 tells the oracle only "something went
wrong". Catch the parse error, put it in `parse_error`, and answer 200. The
oracle distinguishes *parser refused the body* (`reject_app`) from *the request
never reached the handler* (`reject_server`), and it can only do that if a
handler that runs always reports.

**2. Field order is the parser's order.**
The oracle's success criterion is about the **first** field. Serialise fields
from an ordered structure. A Go `map`, a Python `dict` built from a multi-value
mapping, a Ruby `Hash` from `Rack::Utils.parse_nested_query` — any of these can
reorder or collapse duplicates, and the result looks like a finding that is
really a harness bug.

**3. Use the framework's default parser.**
The point of the fleet is what each ecosystem actually ships. Use Werkzeug's
form parser under Flask, `busboy` under Fastify, `mime/multipart` under
`net/http`. Where a framework has no built-in parser, use that language's
most-used library and say which in the `parser` field. Never hand-roll a parser
to make a witness behave.

**4. Accept every method and path.**
Method interchangeability replays identical bytes across `GET`, `TRACE`, `QUERY`
and malformed tokens. A witness that routes only `POST /` answers `reject_server`
for the whole matrix and contributes nothing.

**5. Do not normalise.**
No trimming field names, no lowercasing, no dropping empty values, no decoding
beyond what the parser did. The parser's output is the measurement.

## Ports

`10001`–`10020`, assigned in `witnesses/witnesses.yaml`. The number is stable: a
finding recorded against `py-flask` in run 3 must mean the same server in run
300.

## Adding a witness

1. Pick the next free port, add an entry to `witnesses/witnesses.yaml`.
2. Create `witnesses/<id>/` with a Dockerfile and the server.
3. Add a service to `witnesses/compose.yaml`.
4. Verify with `make verify-contract` — it checks every witness answers, that the
   report validates against the schema, and that `witness` matches the directory.
