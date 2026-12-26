"""Chimera command line.

    chimera targets check                 -- is the fleet up and contract-clean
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
from rich.table import Table

from .config import CampaignConfig, load_targets
from .grammar import InputTree, Mutator, PlaceholderContext, load_packs

app = typer.Typer(add_completion=False, help="Chimera: differential HTTP body-parser fuzzer.")
targets_app = typer.Typer(help="Target fleet operations.")
grammar_app = typer.Typer(help="Grammar pack operations.")
brain_app = typer.Typer(help="The RFC brain.")
app.add_typer(targets_app, name="targets")
app.add_typer(grammar_app, name="grammar")
app.add_typer(brain_app, name="brain")

console = Console()
err = Console(stderr=True, style="bold red")


# ---- targets --------------------------------------------------------------


@targets_app.command("check")
def targets_check(
    targets_file: str = typer.Option("targets/targets.yaml", "--targets"),
    timeout: float = typer.Option(3.0, "--timeout"),
) -> None:
    """Send one well-formed request to each target and check the contract."""
    from .transport import TransportConfig, send_once

    endpoints = load_targets(targets_file)
    probe = _canonical_request()

    async def run() -> list[tuple]:
        config = TransportConfig(connect_timeout=timeout, read_timeout=timeout)
        results = await asyncio.gather(
            *(send_once(ep, probe, config) for ep in endpoints)
        )
        return list(zip(endpoints, results, strict=True))

    rows = asyncio.run(run())

    table = Table(title="Target fleet", show_lines=False)
    for column in ("target", "port", "delivery", "parser", "first field", "contract"):
        table.add_column(column)

    healthy = 0
    for endpoint, response in rows:
        report = response.report or {}
        fields = report.get("fields") or []
        first = fields[0] if fields else None
        first_text = f"{first['name']}={first['value']}" if first else "-"

        problems = _contract_problems(endpoint.name, report, response)
        ok = not problems and first_text == "chimera_f1=chimera_v1"
        if ok:
            healthy += 1

        table.add_row(
            endpoint.name,
            str(endpoint.port),
            response.delivery.value,
            report.get("parser", "-"),
            first_text,
            "[green]ok[/green]" if ok else "[red]" + "; ".join(problems or ["canary lost"]) + "[/red]",
        )

    console.print(table)
    console.print(f"{healthy}/{len(rows)} targets healthy and contract-clean")
    if healthy != len(rows):
        raise typer.Exit(1)


def _canonical_request() -> bytes:
    """A minimal, unambiguously valid multipart request.

    Every target must parse this one. If a target fails it, the target is
    broken, not the implementation it wraps -- so this is the gate that keeps a
    harness bug from being published as a finding.
    """
    boundary = "chimeraBOUNDARY"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="chimera_f1"\r\n'
        "\r\n"
        "chimera_v1\r\n"
        f"--{boundary}--\r\n"
    ).encode()
    head = (
        b"POST /chimera HTTP/1.1\r\n"
        b"Host: localhost\r\n"
        b"X-Chimera-Id: probe\r\n"
        b"Content-Type: multipart/form-data; boundary=" + boundary.encode() + b"\r\n"
        b"Content-Length: " + str(len(body)).encode() + b"\r\n"
        b"Connection: close\r\n\r\n"
    )
    return head + body


def _contract_problems(name: str, report: dict, response) -> list[str]:
    problems = []
    if not report:
        problems.append(f"no report ({response.delivery.value})")
        return problems
    if report.get("target") != name:
        problems.append(f"target id is '{report.get('target')}', expected '{name}'")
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
            console.print(repr(payload))
        else:
            console.print(payload.decode("latin-1").replace("\r", "\\r"))


# ---- fuzz ------------------------------------------------------------------


@app.command("fuzz")
def fuzz(
    config_file: str = typer.Option(None, "--config", "-c", help="Campaign YAML."),
    packs: list[str] = typer.Option(None, "--pack", "-p", help="Override grammar packs."),
    iterations: int = typer.Option(None, "--iterations", "-n"),
    name: str = typer.Option(None, "--name"),
    seed: int = typer.Option(None, "--seed"),
    no_prune: bool = typer.Option(False, "--no-prune", help="Ablation: disable finding-based pruning."),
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
    if no_prune:
        config.prune_on_finding = False
        config.dedup_shapes = False

    campaign = Campaign(config)
    console.print(
        f"campaign [bold]{config.name}[/bold]: pack '{campaign.pack.name}', "
        f"{len(campaign.endpoints)} targets, {config.iterations} iterations\n"
        f"  pruning {'OFF (ablation)' if no_prune else 'on'}, db {config.db_path()}"
    )

    def progress(result, note):
        if note:
            console.print(f"  [{result.iterations}] {note}")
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
        f"  witnesses per distinct finding: {campaign.ledger.pruning_yield():.2f}"
    )


# ---- replay / methods / report ---------------------------------------------


@app.command("replay")
def replay(
    db: str = typer.Argument(..., help="Run database."),
    input_id: str = typer.Argument(..., help="Input id to re-send."),
    targets_file: str = typer.Option("targets/targets.yaml", "--targets"),
    show: bool = typer.Option(False, "--show", help="Print the request instead of sending."),
) -> None:
    """Re-send one recorded input and print each target's verdict."""
    from .oracle import judge
    from .store import Store
    from .transport import broadcast

    store = Store.open(db)
    row = store.conn.execute(
        "SELECT raw_request, seed, mutation_log FROM inputs WHERE input_id = ?", (input_id,)
    ).fetchone()
    if row is None:
        err.print(f"no input {input_id} in {db}")
        raise typer.Exit(1)
    if row["raw_request"] is None:
        err.print(
            f"input {input_id} has no stored bytes (only findings keep them). "
            f"Re-derive it from seed {row['seed']} and mutation log {row['mutation_log']}."
        )
        raise typer.Exit(1)

    payload = bytes(row["raw_request"])
    if show:
        console.print(payload.decode("latin-1").replace("\r", "\\r"))
        return

    endpoints = load_targets(targets_file)
    responses = asyncio.run(broadcast(endpoints, payload))

    table = Table(title=f"replay {input_id}")
    for column in ("target", "verdict", "first field", "error"):
        table.add_column(column)
    for target in sorted(responses):
        verdict = judge(responses[target], "chimera_f1", "chimera_v1")
        first = verdict.first_field
        table.add_row(
            target,
            verdict.verdict.value,
            f"{first[0]}={first[1]}" if first else "-",
            (verdict.parse_error or "")[:50],
        )
    console.print(table)


@app.command("methods")
def methods(
    db: str = typer.Argument(...),
    input_id: str = typer.Argument(...),
    targets_file: str = typer.Option("targets/targets.yaml", "--targets"),
    edges: bool = typer.Option(True, "--edges/--no-edges", help="Include malformed method tokens."),
) -> None:
    """Method interchangeability: replay identical bytes across every method."""
    from .methods import InterchangeMatrix, current_method, variants
    from .oracle import judge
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
    endpoints = load_targets(targets_file)
    matrix = InterchangeMatrix(base_input_id=input_id)
    base = current_method(payload)

    async def run():
        for variant in variants(payload, include_edges=edges, exclude=base):
            responses = await broadcast(endpoints, variant.payload)
            for target, response in responses.items():
                verdict = judge(response, "chimera_f1", "chimera_v1")
                matrix.record(variant.label, target, verdict.verdict.value)

    asyncio.run(run())

    console.print(matrix.render_table())
    console.rule("methods where the fleet splits on carrying a body")
    disagreements = matrix.disagreements()
    if not disagreements:
        console.print("none -- every method handled uniformly")
    for method, accept, refuse in disagreements:
        console.print(f"[bold]{method}[/bold]\n  parsed:  {', '.join(accept)}\n  refused: {', '.join(refuse)}")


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
    for column in ("signature", "class", "witnesses", "first input", "notes"):
        table.add_column(column, overflow="fold")
    for row in rows:
        table.add_row(
            row["signature"], row["finding_class"], str(row["witnesses"]),
            row["first_input"], (row["notes"] or "")[:160],
        )
    console.print(table)

    gaps = store.coverage_gaps()
    dead = [r["target"] for r in gaps if r["total"] and (r["accepted"] or 0) / r["total"] < 0.02]
    if dead:
        console.print(
            f"\n[yellow]coverage warning:[/yellow] {', '.join(dead)} accepted <2% of inputs. "
            "That is usually a grammar problem, not a result about those targets."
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


@brain_app.command("synthesize")
def brain_synthesize(
    focus: str = typer.Option(..., "--focus", "-f", help="What the pack should cover."),
    topic: list[str] = typer.Option(None, "--topic", "-t"),
    name: str = typer.Option(None, "--name", help="Pack name (default: the model's)."),
    extend: list[str] = typer.Option(None, "--extend", help="Existing packs whose symbols may be referenced."),
    out_dir: str = typer.Option("grammars/generated", "--out"),
    write: bool = typer.Option(True, "--write/--dry-run"),
) -> None:
    """Ask the brain for a grammar pack."""
    from .brain import Brain, synthesize, write_pack

    brain = Brain()
    existing = load_packs(list(extend)) if extend else None

    console.print(f"synthesising for: {focus}")
    result = synthesize(
        brain=brain, focus=focus, topics=list(topic) if topic else None,
        existing=existing, pack_name=name,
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
    target = pathlib.Path(path)
    if target.exists():
        err.print(f"{path} already exists")
        raise typer.Exit(1)
    CampaignConfig().dump(target)
    console.print(f"[green]written:[/green] {target}")


def main() -> None:
    try:
        app()
    except KeyboardInterrupt:
        err.print("interrupted")
        sys.exit(130)


if __name__ == "__main__":
    main()
