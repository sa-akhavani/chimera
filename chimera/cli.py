"""Chimera command line.

    chimera witnesses check                 -- is the fleet up and contract-clean
    chimera grammar lint <pack>           -- validate a pack without sending
    chimera grammar sample <pack>         -- show what it generates
    chimera fuzz --config <campaign.yaml> -- run a campaign
    chimera replay <db> <input-id>        -- re-send one recorded input
    chimera methods <db> <input-id>       -- method interchangeability matrix
    chimera report <db>                   -- findings from a run
    chimera brain fetch|synthesize|refine -- the RFC brain
"""

from __future__ import annotations

import asyncio
import pathlib
import random
import sys

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from .config import CampaignConfig, load_witnesses
from .grammar import InputTree, Mutator, PlaceholderContext, load_packs
from .oracle.fleet import PRUNE_SCOPES

app = typer.Typer(add_completion=False, help="Chimera: differential HTTP body-parser fuzzer.")
witnesses_app = typer.Typer(help="Witness fleet operations.")
grammar_app = typer.Typer(help="Grammar pack operations.")
brain_app = typer.Typer(help="The RFC brain.")
edges_app = typer.Typer(help="Edge deployments in front of the witnesses.")
app.add_typer(witnesses_app, name="witnesses")
app.add_typer(edges_app, name="edges")
app.add_typer(grammar_app, name="grammar")
app.add_typer(brain_app, name="brain")

console = Console()
err = Console(stderr=True, style="bold red")


def safe(text: object) -> str:
    """Escape Rich markup in anything a witness or a grammar produced.

    Rich reads square brackets as style tags, and this tool's entire input
    domain is strange bytes: a parsed field named `user[email]` printed raw
    loses the bracketed part, and a parse error containing `[` can swallow the
    rest of a line. Every value that came from a report, a grammar or the
    command line goes through here before it is printed.
    """
    return escape(str(text))


# ---- witnesses --------------------------------------------------------------


@witnesses_app.command("check")
def witnesses_check(
    witnesses_file: str = typer.Option("witnesses/witnesses.yaml", "--witnesses"),
    timeout: float = typer.Option(3.0, "--timeout"),
    kinds: list[str] = typer.Option(None, "--kind", "-k",
                                    help="Body types to probe (default: all four)."),
    strict: bool = typer.Option(
        False, "--strict",
        help="Exit non-zero unless every witness parses every body type. "
             "Without it, only the multipart result gates.",
    ),
    canary_name: str = typer.Option("chimera_f1", "--canary-name",
                                    help="Field name the probe plants."),
    canary_value: str = typer.Option("chimera_v1", "--canary-value",
                                     help="Field value the probe plants."),
) -> None:
    """Probe every witness with one valid request of each body type.

    Coverage is measured, not assumed: a witness that silently ignores a content
    type reports zero fields, which during a campaign is indistinguishable from
    a parser that considered the body and found nothing in it.
    """
    from .config import canary_format_problems
    from .transport import TransportConfig, send_once

    endpoints = load_witnesses(witnesses_file)
    probe_kinds = [k for k in (kinds or BODY_KINDS)]

    # A canary that cannot be expressed in a format produces malformed probes,
    # and the resulting "xml: 5/20" reads like missing XML support rather than
    # an unusable field name.
    for fmt, reason in canary_format_problems(canary_name, canary_value).items():
        scope = "every body type" if fmt == "all" else fmt
        err.print(f"canary is not usable in {safe(scope)}: {safe(reason)}")
        if fmt == "all":
            raise typer.Exit(2)
    for kind in probe_kinds:
        if kind not in BODY_KINDS:
            err.print(f"unknown body kind {kind!r}; known: {', '.join(BODY_KINDS)}")
            raise typer.Exit(2)

    config = TransportConfig(connect_timeout=timeout, read_timeout=timeout)

    async def run() -> dict[str, dict]:
        out: dict[str, dict] = {}
        for kind in probe_kinds:
            probe = _canonical_request(kind, canary_name, canary_value)
            results = await asyncio.gather(
                *(send_once(ep, probe, config) for ep in endpoints)
            )
            out[kind] = dict(zip([e.name for e in endpoints], results, strict=True))
        return out

    by_kind = asyncio.run(run())

    table = Table(title="witness fleet -- body-type coverage")
    table.add_column("witness")
    table.add_column("port", justify="right")
    table.add_column("parser")
    for kind in probe_kinds:
        table.add_column(kind, justify="center")
    table.add_column("contract")

    healthy = 0
    gaps: dict[str, list[str]] = {k: [] for k in probe_kinds}

    for endpoint in endpoints:
        cells = []
        problems: list[str] = []
        for kind in probe_kinds:
            response = by_kind[kind][endpoint.name]
            report = response.report or {}
            fields = report.get("fields") or []
            first = fields[0] if fields else None
            ok = bool(first) and (
                str(first.get("name")) == canary_name
                and str(first.get("value")) == canary_value
            )
            if ok:
                cells.append("[green]ok[/green]")
            else:
                gaps[kind].append(endpoint.name)
                if report.get("parse_error"):
                    cells.append("[red]err[/red]")
                elif response.report is None:
                    cells.append("[red]-[/red]")
                else:
                    cells.append("[yellow]none[/yellow]")
            if kind == "multipart":
                problems = _contract_problems(endpoint.name, report, response)

        multipart_ok = "multipart" not in probe_kinds or (
            endpoint.name not in gaps.get("multipart", [])
        )
        gate_ok = not problems and multipart_ok
        if gate_ok:
            healthy += 1

        parser = (by_kind[probe_kinds[0]][endpoint.name].report or {}).get("parser", "-")
        table.add_row(
            endpoint.name, str(endpoint.port), safe(parser), *cells,
            "[green]ok[/green]" if gate_ok
            else "[red]" + safe("; ".join(problems or ["canary lost"])) + "[/red]",
        )

    console.print(table)
    console.print(f"{healthy}/{len(endpoints)} witnesses contract-clean on multipart")
    for kind in probe_kinds:
        missing = gaps[kind]
        if missing:
            console.print(
                f"  [yellow]{safe(kind)}[/yellow]: {len(endpoints) - len(missing)}/"
                f"{len(endpoints)} recover the canary. Not parsed by: "
                f"{', '.join(missing)}"
            )

    failed = healthy != len(endpoints)
    if strict:
        failed = failed or any(gaps[k] for k in probe_kinds)
    if failed:
        raise typer.Exit(1)


BODY_KINDS = ("multipart", "urlencoded", "json", "xml")


def _canonical_request(
    kind: str = "multipart",
    canary_name: str = "chimera_f1",
    canary_value: str = "chimera_v1",
) -> bytes:
    """A minimal, unambiguously valid request of one body type.

    Every witness must parse all four. If a witness fails one of these, the witness
    is broken, not the implementation it wraps -- so this is the gate that keeps
    a harness bug from being published as a finding.

    The canary maps onto each format's notion of "the first field":
      multipart  -- the first part's name and content
      urlencoded -- the first key and value
      json       -- the first member of the top-level object
      xml        -- the first child element's name and text
    """
    name, value = canary_name, canary_value

    if kind == "multipart":
        boundary = "chimeraBOUNDARY"
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n'
            "\r\n"
            f"{value}\r\n"
            f"--{boundary}--\r\n"
        ).encode()
        ctype = f"multipart/form-data; boundary={boundary}"
    elif kind == "urlencoded":
        body = f"{name}={value}".encode()
        ctype = "application/x-www-form-urlencoded"
    elif kind == "json":
        body = f'{{"{name}":"{value}"}}'.encode()
        ctype = "application/json"
    elif kind == "xml":
        body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            f"<form><{name}>{value}</{name}></form>"
        ).encode()
        ctype = "application/xml"
    else:
        raise ValueError(f"unknown body kind {kind!r}; known: {', '.join(BODY_KINDS)}")

    head = (
        b"POST /chimera HTTP/1.1\r\n"
        b"Host: localhost\r\n"
        b"X-Chimera-Id: probe\r\n"
        b"Content-Type: " + ctype.encode() + b"\r\n"
        b"Content-Length: " + str(len(body)).encode() + b"\r\n"
        b"Connection: close\r\n\r\n"
    )
    return head + body


def _contract_problems(name: str, report: dict, response) -> list[str]:
    problems = []
    if not report:
        problems.append(f"no report ({response.delivery.value})")
        return problems
    if report.get("witness") != name:
        problems.append(f"witness id is '{report.get('witness')}', expected '{name}'")
    for required in ("lang", "framework", "parser", "fields"):
        if required not in report:
            problems.append(f"missing '{required}'")
    if response.status_code != 200:
        problems.append(f"status {response.status_code}, must be 200")
    if report.get("parse_error"):
        problems.append(f"parse_error on a valid request: {report['parse_error'][:60]}")
    return problems


# ---- grammar ---------------------------------------------------------------


@grammar_app.command("lint")
def grammar_lint(packs: list[str] = typer.Argument(..., help="Pack files to load and merge.")) -> None:
    """Validate pack structure without sending anything."""
    pack = load_packs(list(packs))
    problems = pack.validate()
    unreachable = pack.unreachable_symbols()

    console.print(f"pack [bold]{pack.name}[/bold]: {len(pack.rules)} rules, "
                  f"{len(pack.policy.symbol_kinds)} mutable symbols, "
                  f"char pool {len(pack.policy.char_pool)}")

    if unreachable:
        console.print(f"[yellow]unreachable (dead weight): {', '.join(sorted(unreachable))}[/yellow]")
    if problems:
        for problem in problems:
            err.print(f"  {problem}")
        raise typer.Exit(1)
    console.print("[green]valid[/green]")


@grammar_app.command("sample")
def grammar_sample(
    packs: list[str] = typer.Argument(...),
    count: int = typer.Option(5, "--count", "-n"),
    seed: int = typer.Option(0, "--seed"),
    mutate: int = typer.Option(0, "--mutate", help="Apply N mutations to each sample."),
    raw: bool = typer.Option(False, "--raw", help="Print bytes with escapes rather than decoded."),
) -> None:
    """Show what a pack generates. The fastest way to see if a grammar is sane."""
    pack = load_packs(list(packs))
    problems = pack.validate()
    if problems:
        for problem in problems:
            err.print(f"  {problem}")
        raise typer.Exit(1)

    mutator = Mutator(pack, random.Random(seed))
    for i in range(count):
        tree = InputTree.derive(pack, seed + i, PlaceholderContext(request_id=str(seed + i)))
        ops: list = []
        if mutate:
            tree, applied = mutator.mutate(tree, count=mutate)
            ops = applied
        payload = tree.render_checked()

        console.rule(f"seed {seed + i}  shape {tree.shape_digest()}"
                     + (f"  [{', '.join(str(o) for o in ops)}]" if ops else ""))
        if raw:
            console.print(safe(repr(payload)))
        else:
            console.print(safe(payload.decode("latin-1").replace("\r", "\\r")))


# ---- fuzz ------------------------------------------------------------------


@app.command("fuzz")
def fuzz(
    config_file: str = typer.Option(None, "--config", "-c", help="Campaign YAML."),
    packs: list[str] = typer.Option(None, "--pack", "-p", help="Override grammar packs."),
    iterations: int = typer.Option(None, "--iterations", "-n"),
    name: str = typer.Option(None, "--name"),
    seed: int = typer.Option(None, "--seed"),
    no_prune: bool = typer.Option(False, "--no-prune", help="Ablation: disable lineage descent and shape dedup."),
    prune_scope: str = typer.Option(
        None,
        "--prune-scope",
        help="How much of the fleet must fire to close an input: "
        "any | reference | all. Identical with one edge.",
    ),
) -> None:
    """Run a campaign."""
    from .campaign import Campaign

    config = CampaignConfig.load(config_file) if config_file else CampaignConfig()
    if packs:
        config.packs = list(packs)
    if iterations is not None:
        config.iterations = iterations
    if name:
        config.name = name
    if seed is not None:
        config.seed_start = seed
    if prune_scope:
        if prune_scope not in PRUNE_SCOPES:
            raise typer.BadParameter(
                f"unknown prune scope {prune_scope!r}; "
                f"expected one of {', '.join(PRUNE_SCOPES)}"
            )
        config.prune_scope = prune_scope
    if no_prune:
        config.prune_on_finding = False
        config.dedup_shapes = False

    campaign = Campaign(config)
    console.print(
        f"campaign [bold]{config.name}[/bold]: pack '{campaign.pack.name}', "
        f"{len(campaign.endpoints)} endpoints, {config.iterations} iterations\n"
        f"  descent {'OFF (ablation)' if no_prune else 'on'}, "
        f"prune scope {config.prune_scope}"
        f"{' (one edge: all scopes agree)' if len(campaign.edges) == 1 else ''}, "
        f"db {config.db_path()}"
    )

    def progress(result, note):
        if note:
            console.print(f"  [{result.iterations}] {safe(note)}")
        elif result.iterations % 100 == 0:
            console.print(
                f"  [{result.iterations}] delivered={result.delivered} "
                f"findings={result.findings} pruned={result.pruned}",
                style="dim",
            )

    result = campaign.run_sync(progress=progress)
    console.rule("done")
    console.print(result.summary())
    console.print(
        f"  lineage: {campaign.ledger.stats()}\n"
        f"  occurrences per distinct finding: {campaign.ledger.pruning_yield():.2f}"
    )


# ---- replay / methods / report ---------------------------------------------


@app.command("replay")
def replay(
    db: str = typer.Argument(..., help="Run database."),
    input_id: str = typer.Argument(..., help="Input id to re-send."),
    witnesses_file: str = typer.Option("witnesses/witnesses.yaml", "--witnesses"),
    show: bool = typer.Option(False, "--show", help="Print the request instead of sending."),
    canary_name: str = typer.Option(
        None, "--canary-name",
        help="Override the canary read from the run database. Only needed if "
             "the database predates the campaign that planted it.",
    ),
    canary_value: str = typer.Option(None, "--canary-value"),
) -> None:
    """Re-send one recorded input and print each witness's verdict."""
    from .oracle import judge, planted_canary
    from .store import Store
    from .transport import broadcast

    store = Store.open(db)
    row = store.conn.execute(
        "SELECT raw_request, seed, mutation_log, mutation_count, parent_id"
        " FROM inputs WHERE input_id = ?",
        (input_id,),
    ).fetchone()
    if row is None:
        err.print(f"no input {input_id} in {db}")
        raise typer.Exit(1)
    if row["raw_request"] is None:
        err.print(
            f"input {input_id} has no stored bytes (only findings keep them). "
            f"To reconstruct it, replay the whole chain from the root: seed "
            f"{row['seed']}, parent {row['parent_id']}, "
            f"mutation_count={row['mutation_count']} (NULL means the count was "
            f"drawn from the key, which replay reproduces), log "
            f"{row['mutation_log']}. Re-applying the log alone is not enough: "
            f"an operator that declines leaves the log shorter than the count."
        )
        raise typer.Exit(1)

    payload = bytes(row["raw_request"])
    if show:
        console.print(payload.decode("latin-1").replace("\r", "\\r"))
        return

    # The canary comes from the run, not from a default: scoring a replay
    # against a different field than the campaign planted reports every witness
    # as having lost it.
    stored_name, stored_value = store.canary()
    name_used = canary_name or stored_name
    value_used = canary_value or stored_value

    endpoints = load_witnesses(witnesses_file)
    responses = asyncio.run(broadcast(endpoints, payload))
    planted = planted_canary(payload, name_used, value_used)

    table = Table(title=f"replay {input_id}  (canary {safe(name_used)}={safe(value_used)})")
    for column in ("witness", "verdict", "first field", "error"):
        table.add_column(column)
    for witness in sorted(responses):
        verdict = judge(responses[witness], name_used, value_used, planted)
        first = verdict.first_field
        table.add_row(
            witness,
            verdict.verdict.value,
            safe(f"{first[0]}={first[1]}") if first else "-",
            safe((verdict.parse_error or "")[:50]),
        )
    console.print(table)


@app.command("methods")
def methods(
    db: str = typer.Argument(...),
    input_id: str = typer.Argument(...),
    witnesses_file: str = typer.Option("witnesses/witnesses.yaml", "--witnesses"),
    edges: bool = typer.Option(True, "--edges/--no-edges", help="Include malformed method tokens."),
    canary_name: str = typer.Option(
        None, "--canary-name",
        help="Override the canary read from the run database. Only needed if "
             "the database predates the campaign that planted it.",
    ),
    canary_value: str = typer.Option(None, "--canary-value"),
) -> None:
    """Method interchangeability: replay identical bytes across every method."""
    from .methods import InterchangeMatrix, current_method, variants
    from .oracle import judge, planted_canary
    from .store import Store
    from .transport import broadcast

    store = Store.open(db)
    row = store.conn.execute(
        "SELECT raw_request FROM inputs WHERE input_id = ?", (input_id,)
    ).fetchone()
    if row is None or row["raw_request"] is None:
        err.print(f"no stored bytes for input {input_id} in {db}")
        raise typer.Exit(1)

    stored_name, stored_value = store.canary()
    name_used = canary_name or stored_name
    value_used = canary_value or stored_value

    payload = bytes(row["raw_request"])
    endpoints = load_witnesses(witnesses_file)
    matrix = InterchangeMatrix(base_input_id=input_id, axis="method")
    base = current_method(payload)

    async def run():
        for variant in variants(payload, include_edges=edges, exclude=base):
            responses = await broadcast(endpoints, variant.payload)
            planted = planted_canary(variant.payload, name_used, value_used)
            for pair, response in responses.items():
                verdict = judge(response, name_used, value_used, planted)
                matrix.record(variant.label, pair, verdict.verdict.value)

    asyncio.run(run())

    console.print(matrix.render_table())
    console.rule("methods where the fleet splits on carrying a body")
    disagreements = matrix.disagreements()
    if not disagreements:
        console.print("none -- every method handled uniformly")
    for method, accept, refuse in disagreements:
        console.print(f"[bold]{method}[/bold]\n  parsed:  {', '.join(accept)}\n  refused: {', '.join(refuse)}")


@app.command("content-types")
def content_types(
    db: str = typer.Argument(...),
    input_id: str = typer.Argument(...),
    witnesses_file: str = typer.Option("witnesses/witnesses.yaml", "--witnesses"),
    edges_file: str = typer.Option("witnesses/edges.yaml", "--edges-file"),
    all_edges: bool = typer.Option(
        False, "--all-edges",
        help="Send through every configured edge, not the control alone. A "
             "proxy that rewrites Content-Type is exactly what this mode "
             "measures, so this is worth the extra round trips.",
    ),
    packs: list[str] = typer.Option(
        None, "--pack", "-p",
        help="Grammar packs to take declared types from. Defaults to all four "
             "core packs, so the matrix spans every body format.",
    ),
    samples: int = typer.Option(24, "--samples", help="Derivations per pack."),
    duplicates: bool = typer.Option(True, "--duplicates/--no-duplicates"),
    absent: bool = typer.Option(True, "--absent/--no-absent"),
    canary_name: str = typer.Option(None, "--canary-name"),
    canary_value: str = typer.Option(None, "--canary-value"),
) -> None:
    """Content-Type interchangeability: hold the body, vary what it claims to be.

    The declared types are rendered from the grammar packs rather than listed
    here, so every column carries the citation of the rule that produced it and
    the corpus grows as the grammar does.
    """
    from .edges import load_edges
    from .interchange import InterchangeMatrix
    from .mediatype import (
        VariantPlan,
        bare_type,
        current_content_type,
        declared_types,
        variants,
    )
    from .oracle import judge, planted_canary
    from .store import Store
    from .transport import broadcast

    store = Store.open(db)
    row = store.conn.execute(
        "SELECT raw_request FROM inputs WHERE input_id = ?", (input_id,)
    ).fetchone()
    if row is None or row["raw_request"] is None:
        err.print(f"no stored bytes for input {input_id} in {db}")
        raise typer.Exit(1)
    payload = bytes(row["raw_request"])

    if current_content_type(payload) is None:
        err.print(
            f"input {input_id} has no Content-Type header. This mode varies an "
            "existing header rather than inventing one: a fabricated request is "
            "not evidence."
        )
        raise typer.Exit(1)

    stored_name, stored_value = store.canary()
    name_used = canary_name or stored_name
    value_used = canary_value or stored_value

    names = list(packs) if packs else [
        "grammars/multipart-core.yaml", "grammars/urlencoded-core.yaml",
        "grammars/json-core.yaml", "grammars/xml-core.yaml",
    ]
    loaded = {}
    for name in names:
        try:
            loaded[pathlib.Path(name).stem] = load_packs([name])
        except Exception as exc:  # noqa: BLE001 -- report and carry on
            err.print(f"could not load {safe(name)}: {safe(exc)}")
    types = declared_types(
        loaded, samples=samples, canary_name=name_used, canary_value=value_used
    )
    if not types:
        err.print("no <content-type> rule in any pack given")
        raise typer.Exit(1)

    fleet = load_edges(edges_file)
    only = None if all_edges else [e.name for e in fleet.enabled()][:1]
    endpoints = load_witnesses(witnesses_file, edges=fleet, only_edges=only)

    plan = VariantPlan(include_absent=absent, include_duplicate=duplicates)
    all_variants = variants(payload, types, plan)
    console.print(
        f"{len(all_variants)} variants from {len(loaded)} pack(s) "
        f"x {len(endpoints)} endpoint(s) "
        f"(baseline: {safe(current_content_type(payload))})"
    )

    matrix = InterchangeMatrix(base_input_id=input_id, axis="content-type")
    citations: dict[str, str] = {}

    async def run():
        for variant in all_variants:
            responses = await broadcast(endpoints, variant.payload)
            planted = planted_canary(variant.payload, name_used, value_used)
            citations[variant.label] = variant.notes
            for pair, response in responses.items():
                verdict = judge(response, name_used, value_used, planted)
                matrix.record(variant.label, pair, verdict.verdict.value)

    asyncio.run(run())

    console.rule("declared types where the fleet splits on parsing a body")
    disagreements = matrix.disagreements()
    if not disagreements:
        console.print("none -- every declared type handled uniformly")
    for label, accept, refuse in disagreements:
        console.print(
            f"[bold]{safe(label)}[/bold]  [dim]{safe(citations.get(label, ''))}[/dim]\n"
            f"  parsed:  {safe(', '.join(accept))}\n"
            f"  refused: {safe(', '.join(refuse))}"
        )

    # Two different questions, and conflating them would misreport both.
    baseline = bare_type(current_content_type(payload) or "")
    by_variant = {v.label: v for v in all_variants}
    conflicting: list[tuple[str, list[str]]] = []
    tolerated: list[tuple[str, list[str]]] = []
    for label, who in sorted(matrix.recovered_canary().items()):
        if not who:
            continue
        variant = by_variant.get(label)
        declared = variant.source.value if variant and variant.source else ""
        if variant and variant.kind == "declared" and bare_type(declared) != baseline:
            conflicting.append((label, who))
        else:
            tolerated.append((label, who))

    console.rule("canary recovered under a CONFLICTING declared type")
    if not conflicting:
        console.print(
            "none -- every witness that parsed the body was told it was "
            f"{safe(baseline)}"
        )
    for label, who in conflicting:
        console.print(
            f"[bold]{safe(label)}[/bold] -> {safe(', '.join(who))}\n"
            f"  [dim]the body was parsed despite being declared a different "
            f"type: this witness examined the content rather than trusting the "
            f"header. RFC 9110 §8.3 permits that, which is why two tiers of one "
            f"stack can legitimately disagree.[/dim]"
        )

    console.rule(f"canary recovered under a malformed {safe(baseline)} declaration")
    if not tolerated:
        console.print("none")
    for label, who in tolerated:
        console.print(f"  {safe(label)} -> {safe(', '.join(who))}")


@app.command("minimize")
def minimize_cmd(
    db: str = typer.Argument(..., help="Run database."),
    signature: str = typer.Option(None, "--signature", "-s",
                                  help="One finding; default is all of them."),
    witnesses_file: str = typer.Option("witnesses/witnesses.yaml", "--witnesses"),
    class_only: bool = typer.Option(
        False, "--class-only",
        help="Hold only the finding CLASS, not the exact signature. Looser, so "
             "it reduces further, but the result may be a different bug.",
    ),
    max_probes: int = typer.Option(600, "--max-probes"),
    max_seconds: float = typer.Option(60.0, "--max-seconds",
                                      help="Wall-clock budget per finding."),
    probe_timeout: float = typer.Option(
        0.4, "--probe-timeout",
        help="Read timeout per probe. A healthy fleet answers in ~15ms; "
             "reductions that make a parser wait are what costs time.",
    ),
    write: bool = typer.Option(True, "--write/--dry-run",
                               help="Store the minimized bytes on the input."),
    canary_name: str = typer.Option(
        None, "--canary-name",
        help="Override the canary read from the run database. Only needed if "
             "the database predates the campaign that planted it.",
    ),
    canary_value: str = typer.Option(None, "--canary-value"),
) -> None:
    """Delta-debug findings down to the bytes that matter.

    Separate from `fuzz` on purpose: minimizing one finding costs tens to
    hundreds of fleet probes, which is worth paying once for a bug report and
    not worth paying inline for every finding a campaign produces.
    """
    from .oracle import FindingClass, minimize
    from .store import Store
    from .transport import TransportConfig

    store = Store.open(db)
    endpoints = load_witnesses(witnesses_file)
    parsers = {e.name: e.parser for e in endpoints if e.parser}

    # ddmin holds the signature invariant, and the signature depends on the
    # canary: scoring against the wrong field makes every reduction "hold"
    # vacuously, and the minimizer deletes the entire body.
    stored_name, stored_value = store.canary()
    name_used = canary_name or stored_name
    value_used = canary_value or stored_value

    if signature:
        rows = [r for r in store.findings() if r["signature"] == signature]
        if not rows:
            err.print(f"no finding {signature} in {db}")
            raise typer.Exit(1)
    else:
        rows = store.findings()

    transport = TransportConfig()
    total_before = total_after = 0

    for row in rows:
        raw = store.conn.execute(
            "SELECT raw_request FROM inputs WHERE input_id = ?", (row["first_input"],)
        ).fetchone()
        if raw is None or raw["raw_request"] is None:
            continue
        payload = bytes(raw["raw_request"])

        console.rule(f"{row['signature']} ({row['finding_class']})")
        result = asyncio.run(
            minimize(
                endpoints, payload, row["signature"],
                FindingClass(row["finding_class"]),
                name_used, value_used,
                transport=transport, parsers=parsers,
                class_only=class_only, max_probes=max_probes,
                max_seconds=max_seconds, probe_timeout=probe_timeout,
            )
        )

        if not result.held_invariant:
            err.print("  " + "; ".join(result.notes))
            continue

        console.print(f"  {result.summary()}")
        for note in result.notes:
            console.print(f"  [dim]{safe(note)}[/dim]")
        console.print(safe(result.render()))

        total_before += len(result.original)
        total_after += len(result.minimized)

        if write:
            store.conn.execute(
                "UPDATE inputs SET minimized_request = ? WHERE input_id = ?",
                (result.minimized, row["first_input"]),
            )

    if total_before:
        console.rule("total")
        console.print(
            f"{total_before} -> {total_after} bytes "
            f"({total_after / total_before:.0%}) across {len(rows)} finding(s)"
        )
        console.print(
            "Two findings that minimize to the same bytes are one bug -- compare "
            "them before writing either up."
        )


@app.command("report")
def report(
    db: str = typer.Argument(...),
    finding_class: str = typer.Option(None, "--class", help="Filter by finding class."),
    limit: int = typer.Option(40, "--limit"),
) -> None:
    """Findings from a run, most-witnessed first."""
    from .store import Store

    store = Store.open(db)
    rows = store.findings(finding_class)[:limit]
    if not rows:
        console.print("no findings recorded")
        return

    table = Table(title=f"findings in {db}")
    for column in ("signature", "class", "occurrences", "first input", "notes"):
        table.add_column(column, overflow="fold")
    for row in rows:
        table.add_row(
            row["signature"], row["finding_class"], str(row["occurrences"]),
            row["first_input"], safe((row["notes"] or "")[:160]),
        )
    console.print(table)

    gaps = store.coverage_gaps()
    dead = [r["witness"] for r in gaps if r["total"] and (r["accepted"] or 0) / r["total"] < 0.02]
    if dead:
        console.print(
            f"\n[yellow]coverage warning:[/yellow] {', '.join(dead)} accepted <2% of inputs. "
            "That is usually a grammar problem, not a result about those witnesses."
        )


# ---- edges -----------------------------------------------------------------


@edges_app.command("list")
def edges_list(
    edges_file: str = typer.Option("witnesses/edges.yaml", "--edges"),
) -> None:
    """Show the configured edges."""
    from .edges import load_edges

    fleet = load_edges(edges_file)
    table = Table(title=f"edges in {edges_file}")
    for column in ("edge", "kind", "software", "ports", "enabled", "notes"):
        table.add_column(column, overflow="fold")
    for edge in fleet.edges:
        if edge.is_direct:
            ports = "witness ports"
        else:
            lo = edge.port_base
            ports = f"{lo}-{lo + 19}"
        table.add_row(
            safe(edge.name),
            edge.kind,
            safe(f"{edge.software} {edge.version}".strip() or "-"),
            ports,
            "yes" if edge.enabled else "no",
            safe((edge.notes or "").strip()[:90]),
        )
    console.print(table)
    enabled = [e.name for e in fleet.enabled()]
    console.print(f"enabled: {', '.join(enabled) or '(none)'}")
    if len(enabled) == 1 and enabled[0] == "direct":
        console.print(
            "[dim]Only the control edge is enabled: this campaign asks about "
            "parsers alone. Enable an edge to also ask what a deployment does "
            "to the request.[/dim]"
        )


@edges_app.command("check")
def edges_check(
    witnesses_file: str = typer.Option("witnesses/witnesses.yaml", "--witnesses"),
    edges_file: str = typer.Option("witnesses/edges.yaml", "--edges"),
    canary_name: str = typer.Option("chimera_f1", "--canary-name"),
    canary_value: str = typer.Option("chimera_v1", "--canary-value"),
) -> None:
    """Send one valid request through every (edge, witness) pair.

    This is the control measurement for the edge layer: an edge that cannot
    carry an unambiguously valid multipart request is misconfigured, and every
    finding behind it would be an artefact of that. Run it before a campaign.
    """
    from .edges import load_edges
    from .oracle import judge, planted_canary
    from .transport import broadcast

    fleet = load_edges(edges_file)
    endpoints = load_witnesses(witnesses_file, edges=fleet)
    payload = _canonical_request("multipart", canary_name, canary_value)
    planted = planted_canary(payload, canary_name, canary_value)
    responses = asyncio.run(broadcast(endpoints, payload))

    verdicts = {
        pair: judge(resp, canary_name, canary_value, planted)
        for pair, resp in responses.items()
    }
    edges = sorted({v.edge for v in verdicts.values()})
    witnesses = sorted({v.witness for v in verdicts.values()})

    table = Table(title="control request through every (edge, witness) pair")
    table.add_column("witness")
    for edge in edges:
        table.add_column(edge)
    for witness in witnesses:
        cells = []
        for edge in edges:
            verdict = verdicts.get(f"{edge}/{witness}")
            if verdict is None:
                cells.append("-")
            elif verdict.verdict.is_success:
                cells.append("[green]ok[/green]")
            else:
                cells.append(f"[red]{verdict.verdict.value}[/red]")
        table.add_row(safe(witness), *cells)
    console.print(table)

    broken: dict[str, int] = {}
    for verdict in verdicts.values():
        if not verdict.verdict.is_success:
            broken[verdict.edge] = broken.get(verdict.edge, 0) + 1
    for edge in edges:
        bad = broken.get(edge, 0)
        state = "[green]clean[/green]" if not bad else f"[red]{bad} failing[/red]"
        console.print(f"  {safe(edge):12s} {len(witnesses) - bad}/{len(witnesses)} {state}")
    if broken:
        console.print(
            "[yellow]An edge that cannot carry a valid request makes every "
            "finding behind it an artefact. Fix before running a campaign.[/yellow]"
        )
        raise typer.Exit(1)


@app.command("by-edge")
def by_edge(
    db: str = typer.Argument(..., help="Run database."),
    input_id: str = typer.Option(None, "--input", help="One input's pair matrix."),
    limit: int = typer.Option(30, "--limit"),
) -> None:
    """Which class belongs to which (edge, witness) pair.

    Without ``--input``: the whole run, aggregated. With it: the matrix for one
    input, which is what a bug report quotes.
    """
    from .store import Store

    store = Store.open(db)

    if input_id:
        rows = store.pair_matrix(input_id)
        if not rows:
            err.print(f"no pair data for {input_id} in {db}")
            raise typer.Exit(1)
        table = Table(title=f"{input_id}: (edge, witness) pairs")
        for column in ("edge", "witness", "parser", "verdict", "class", "edge effect"):
            table.add_column(column, overflow="fold")
        for row in rows:
            effect = row["effect_kind"] or ""
            table.add_row(
                safe(row["edge"]), safe(row["witness"]), safe(row["parser"] or "-"),
                row["verdict"], row["within_edge_class"],
                f"[yellow]{effect}[/yellow]" if effect else "",
            )
        console.print(table)
        return

    profile = store.edge_class_profile()
    if not profile:
        console.print(
            "no per-edge data in this run -- it predates the edge layer, or it "
            "ran with the control edge alone"
        )
        return

    table = Table(title=f"finding classes per edge in {db}")
    for column in ("edge", "class", "inputs"):
        table.add_column(column)
    for row in profile:
        table.add_row(safe(row["edge"]), row["finding_class"], str(row["n"]))
    console.print(table)

    effects = store.edge_effect_profile()[:limit]
    if effects:
        effect_table = Table(
            title="edge effects: pairs where the edge changed the parser's answer"
        )
        for column in ("edge", "witness", "parser", "kind", "inputs"):
            effect_table.add_column(column, overflow="fold")
        for row in effects:
            effect_table.add_row(
                safe(row["edge"]), safe(row["witness"]), safe(row["parser"] or "-"),
                row["effect_kind"], str(row["n"]),
            )
        console.print(effect_table)
        console.print(
            "[dim]altered = the parser read different content than on the "
            "reference edge; the bytes that reached it were not the bytes that "
            "were sent.[/dim]"
        )


# ---- brain -----------------------------------------------------------------


@brain_app.command("fetch")
def brain_fetch(force: bool = typer.Option(False, "--force", help="Re-download cached RFCs.")) -> None:
    """Download the indexed RFCs into rfcs/cache/."""
    from .brain import fetch_all, load_index

    entries = load_index()
    console.print(f"fetching {len(entries)} RFCs from rfc-editor.org")
    fetch_all(entries, force=force, on_each=lambda e, p, how: console.print(
        f"  RFC {e.number:<5} {how:<8} {e.title}"))
    console.print("[green]corpus ready[/green]")


@brain_app.command("corpus")
def brain_corpus(
    topic: list[str] = typer.Option(None, "--topic", "-t"),
    status: list[str] = typer.Option(None, "--status", help="current | obsoleted | historic"),
    check: bool = typer.Option(True, "--check/--no-check", help="Validate section numbers."),
) -> None:
    """Inspect the corpus: size per topic, and whether its sections resolve.

    Run this after editing rfcs/index.yaml. A mis-numbered section does not
    fail loudly -- the slicer emits a placeholder and carries on -- so without
    this the one clause that mattered can be silently missing from every prompt.
    """
    from .brain.corpus import build_corpus_block, check_sections, load_index, select

    entries = load_index()
    console.print(
        f"catalogue: {len(entries)} RFCs, "
        f"{len([e for e in entries if e.is_superseded])} superseded"
    )

    if check:
        problems = check_sections(entries)
        if problems:
            for problem in problems:
                err.print(f"  {problem}")
            raise typer.Exit(1)
        console.print("[green]all named sections resolve[/green]")

    table = Table(title="corpus size by topic")
    for column in ("topic", "RFCs", "superseded", "~tokens", "status"):
        table.add_column(column, justify="right" if column != "topic" else "left")

    topics = list(topic) if topic else sorted({e.topic for e in entries})
    for name in topics:
        selected = select(entries, topics=[name], statuses=list(status) if status else None)
        if not selected:
            continue
        try:
            size = len(build_corpus_block(
                entries, topics=[name], statuses=list(status) if status else None
            )) // 4
            state, shown = "[green]ok[/green]", f"{size:,}"
        except ValueError:
            state, shown = "[red]over budget[/red]", "-"
        table.add_row(
            name,
            str(len(selected)),
            str(len([e for e in selected if e.is_superseded])),
            shown,
            state,
        )
    console.print(table)
    console.print(
        "An over-budget topic is normal: narrow with --status current, or give "
        "the entry tighter `sections` in rfcs/index.yaml."
    )


@brain_app.command("abnf")
def brain_abnf(
    topic: list[str] = typer.Option(None, "--topic", "-t"),
    limit: int = typer.Option(60, "--limit"),
) -> None:
    """Show the ABNF extracted mechanically from the corpus. No API call."""
    from .brain import extract_many, load_index
    from .brain.corpus import load_doc

    entries = [e for e in load_index() if not topic or e.topic in topic]
    if not entries:
        err.print(f"no RFCs match topics {list(topic or [])}")
        raise typer.Exit(1)
    abnf = extract_many({e.number: load_doc(e).text for e in entries})
    console.print(f"{len(abnf)} ABNF rules from {len(entries)} RFCs")
    console.print(abnf.render(limit=limit))


@brain_app.command("scan")
def brain_scan(
    topic: list[str] = typer.Option(None, "--topic", "-t"),
    status: list[str] = typer.Option(None, "--status"),
    limit: int = typer.Option(10, "--limit", help="How many ranked clauses to show."),
) -> None:
    """Scan the corpus for underspecified clauses. No API call.

    The deterministic half of ambiguity hunting: clauses carrying a permissive
    RFC 2119 keyword or a hedging phrase. Run it before `brain ambiguities` to
    see what would be asked about, and at what cost.
    """
    from .brain import load_index, rank, scan_corpus

    entries = load_index()
    report = scan_corpus(
        entries,
        topics=list(topic) if topic else None,
        statuses=list(status) if status else None,
    )
    console.print(
        f"{len(report)} candidate clauses across {len(report.by_rfc())} RFCs"
    )
    console.print(f"  by kind: {report.by_kind()}")

    table = Table(title="most promising clauses")
    for column in ("rfc", "§", "status", "kind", "keyword"):
        table.add_column(column)
    for candidate in rank(report.candidates, limit):
        table.add_row(
            candidate.rfc, candidate.section, candidate.status,
            candidate.kind, candidate.keyword,
        )
    console.print(table)
    console.print(
        "Ranking prefers clauses that are both permissive and hedged, prefers "
        "superseded documents, and caps per-RFC so one verbose specification "
        "cannot crowd out the rest."
    )


@brain_app.command("ambiguities")
def brain_ambiguities(
    topic: list[str] = typer.Option(None, "--topic", "-t"),
    status: list[str] = typer.Option(None, "--status"),
    max_candidates: int = typer.Option(50, "--max-candidates"),
    conflicts: bool = typer.Option(
        True, "--conflicts/--no-conflicts",
        help="Also compare current/superseded pairs for answers that differ "
             "on the same bytes.",
    ),
    out: str = typer.Option("grammars/generated/ambiguities.yaml", "--out"),
) -> None:
    """Ask the brain which underspecified clauses admit two implementations."""
    import yaml as _yaml

    from .brain import Brain, find_ambiguities, find_conflicts, load_index

    brain = Brain()
    entries = load_index()

    report = find_ambiguities(
        brain, entries,
        topics=list(topic) if topic else None,
        statuses=list(status) if status else None,
        max_candidates=max_candidates,
    )
    if conflicts:
        report.conflicts = find_conflicts(
            brain, entries, topics=list(topic) if topic else None
        )

    console.print(report.summary())
    console.print(f"usage: {brain.usage.as_dict()} "
                  f"(cache hit {brain.usage.cache_hit_ratio:.0%})")

    for ambiguity in report.reportable():
        console.rule(f"RFC{ambiguity.rfc} §{ambiguity.section}")
        console.print(ambiguity.render())
    for conflict in report.conflicts:
        if conflict.same_bytes_differ:
            console.rule("cross-specification conflict")
            console.print(conflict.render())

    if report.unverified_quotes:
        err.print(
            f"{len(report.unverified_quotes)} clause quote(s) were not found in "
            "the corpus. Those entries are unsourced -- check them before use."
        )

    path = pathlib.Path(out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_yaml.safe_dump(report.as_dict(), sort_keys=False, width=100))
    console.print(f"[green]written:[/green] {path}")
    console.print(
        f"Feed them into a pack with:\n"
        f"  chimera brain synthesize --ambiguities {path} "
        f"-f \"<what the pack should cover>\""
    )


@brain_app.command("synthesize")
def brain_synthesize(
    focus: str = typer.Option(..., "--focus", "-f", help="What the pack should cover."),
    topic: list[str] = typer.Option(None, "--topic", "-t"),
    status: list[str] = typer.Option(
        None, "--status",
        help="Restrict the corpus: current | obsoleted | historic. "
             "Dropping superseded text is cheaper but forfeits the "
             "current-versus-superseded comparison.",
    ),
    name: str = typer.Option(None, "--name", help="Pack name (default: the model's)."),
    extend: list[str] = typer.Option(None, "--extend", help="Existing packs whose symbols may be referenced."),
    ambiguities_file: str = typer.Option(
        None, "--ambiguities",
        help="An ambiguities.yaml from `brain ambiguities`. Rules will witness "
             "those clauses first.",
    ),
    out_dir: str = typer.Option("grammars/generated", "--out"),
    write: bool = typer.Option(True, "--write/--dry-run"),
) -> None:
    """Ask the brain for a grammar pack."""
    import yaml as _yaml

    from .brain import Brain, synthesize, write_pack
    from .brain.ambiguity import Ambiguity, Reading

    brain = Brain()
    existing = load_packs(list(extend)) if extend else None

    recorded = None
    if ambiguities_file:
        doc = _yaml.safe_load(pathlib.Path(ambiguities_file).read_text()) or {}
        recorded = [
            Ambiguity(
                rfc=str(a.get("rfc", "")), section=str(a.get("section", "")),
                clause=a.get("clause", ""), why_ambiguous=a.get("why_ambiguous", ""),
                readings=[Reading(**r) for r in (a.get("readings") or [])],
                discriminating_input=a.get("discriminating_input", ""),
                affects_first_field=bool(a.get("affects_first_field")),
                confidence=str(a.get("confidence", "low")),
                quote_verified=bool(a.get("quote_verified")),
            )
            for a in (doc.get("ambiguities") or [])
        ]
        # Only sourced, first-field-reaching ambiguities drive grammar: an
        # unverified quote is unsourced, and one that cannot reach the first
        # field produces rules the oracle cannot score.
        recorded = [
            a for a in recorded
            if a.quote_verified and a.affects_first_field
            and a.confidence in ("high", "medium")
        ]
        console.print(f"using {len(recorded)} sourced ambiguities from {ambiguities_file}")

    console.print(f"synthesising for: {focus}")
    result = synthesize(
        brain=brain, focus=focus, topics=list(topic) if topic else None,
        statuses=list(status) if status else None,
        existing=existing, pack_name=name, ambiguities=recorded,
    )
    console.print(result.report())
    console.print(f"usage: {brain.usage.as_dict()} "
                  f"(cache hit {brain.usage.cache_hit_ratio:.0%})")

    for hypothesis in result.hypotheses:
        console.print(f"  [dim]hypothesis:[/dim] {hypothesis.claim}")

    if not result.ok:
        err.print("pack failed validation; not written")
        raise typer.Exit(1)
    if write:
        path = write_pack(result, out_dir)
        console.print(f"[green]written:[/green] {path}")


@brain_app.command("refine")
def brain_refine(
    db: str = typer.Argument(..., help="Run database to learn from."),
    task: str = typer.Option(
        "Generalise the confirmed splits and close the coverage gaps.", "--task"
    ),
    topic: list[str] = typer.Option(None, "--topic", "-t"),
    current: list[str] = typer.Option(None, "--current", help="Packs the campaign used."),
    name: str = typer.Option("refined", "--name"),
    out_dir: str = typer.Option("grammars/generated", "--out"),
    write: bool = typer.Option(True, "--write/--dry-run"),
) -> None:
    """Feed oracle results back to the brain and get follow-on grammar."""
    from .brain import Brain, write_pack
    from .brain import refine as run_refine
    from .store import Store

    brain = Brain()
    store = Store.open(db)
    existing = load_packs(list(current)) if current else None

    result, feedback = run_refine(
        brain=brain, store=store, task=task, current=existing,
        topics=list(topic) if topic else None, pack_name=name,
    )

    console.print(f"fed back: {feedback.totals}")
    console.print(result.report())
    console.print(f"usage: {brain.usage.as_dict()} "
                  f"(cache hit {brain.usage.cache_hit_ratio:.0%})")
    for hypothesis in result.hypotheses:
        console.print(f"  [dim]hypothesis:[/dim] {hypothesis.claim}")

    if not result.ok:
        err.print("pack failed validation; not written")
        raise typer.Exit(1)
    if write:
        path = write_pack(result, out_dir)
        console.print(f"[green]written:[/green] {path}")
        console.print(
            f"Merge it onto the campaign's packs rather than replacing them:\n"
            f"  chimera fuzz -p {' -p '.join(current or ['<original>'])} -p {path}"
        )


@app.command("init")
def init(path: str = typer.Option("campaign.yaml", "--out")) -> None:
    """Write a campaign config with the defaults, as a starting point."""
    witness = pathlib.Path(path)
    if witness.exists():
        err.print(f"{path} already exists")
        raise typer.Exit(1)
    CampaignConfig().dump(witness)
    console.print(f"[green]written:[/green] {witness}")


def main() -> None:
    try:
        app()
    except KeyboardInterrupt:
        err.print("interrupted")
        sys.exit(130)


if __name__ == "__main__":
    main()
