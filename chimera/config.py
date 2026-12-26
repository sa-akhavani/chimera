"""Campaign configuration.

A campaign is fully described by this object plus the grammar packs it names.
Everything that affects results is here and gets written into the run database,
so a result can be reproduced from the database alone.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
from dataclasses import asdict, dataclass, field

import yaml

from .grammar.placeholders import LengthPolicy
from .oracle.compare import DEFAULT_REPORTABLE, FindingClass
from .transport.raw import TargetEndpoint, TransportConfig

DEFAULT_TARGETS_FILE = "targets/targets.yaml"


@dataclass
class CampaignConfig:
    name: str = "chimera-run"
    packs: list[str] = field(default_factory=lambda: ["grammars/multipart-core.yaml"])
    targets_file: str = DEFAULT_TARGETS_FILE
    only_targets: list[str] = field(default_factory=list)
    skip_targets: list[str] = field(default_factory=list)

    seed_start: int = 0
    iterations: int = 1000
    mutate_probability: float = 0.8
    """Share of iterations that descend from an existing input rather than
    deriving a fresh one. Fresh derivations keep structural diversity; descent
    reaches deeper, stranger inputs. 0.8 favours descent while guaranteeing a
    steady trickle of new structures."""

    max_generation: int = 12
    depth_bias: float = 0.5
    dedup_shapes: bool = True
    prune_on_finding: bool = True
    """The plan's rule. Off only for an ablation measuring what pruning buys."""

    canary_name: str = "chimera_f1"
    canary_value: str = "chimera_v1"
    host_header: str = "localhost"
    uri: str = "/chimera"
    length_policy: str = LengthPolicy.HONEST.value

    reportable: list[str] = field(default_factory=lambda: [c.value for c in DEFAULT_REPORTABLE])
    store_raw_for_findings: bool = True

    connect_timeout: float = 3.0
    read_timeout: float = 5.0
    settle_ms: int = 0

    run_dir: str = "runs"

    # ---- derived ----------------------------------------------------------

    def transport(self) -> TransportConfig:
        return TransportConfig(
            connect_timeout=self.connect_timeout,
            read_timeout=self.read_timeout,
            settle_ms=self.settle_ms,
        )

    def reportable_classes(self) -> tuple[FindingClass, ...]:
        return tuple(FindingClass(c) for c in self.reportable)

    def length_policy_enum(self) -> LengthPolicy:
        return LengthPolicy(self.length_policy)

    def digest(self) -> str:
        blob = json.dumps(asdict(self), sort_keys=True).encode()
        return hashlib.sha256(blob).hexdigest()[:16]

    def db_path(self) -> pathlib.Path:
        return pathlib.Path(self.run_dir) / f"{self.name}.sqlite"

    # ---- io ----------------------------------------------------------------

    @classmethod
    def load(cls, path: str | pathlib.Path) -> CampaignConfig:
        doc = yaml.safe_load(pathlib.Path(path).read_text()) or {}
        known = {f for f in cls.__dataclass_fields__}
        unknown = set(doc) - known
        if unknown:
            raise ValueError(
                f"unknown campaign config keys: {', '.join(sorted(unknown))}. "
                f"Known keys: {', '.join(sorted(known))}"
            )
        return cls(**doc)

    def dump(self, path: str | pathlib.Path) -> None:
        pathlib.Path(path).write_text(yaml.safe_dump(asdict(self), sort_keys=True))

    def as_dict(self) -> dict:
        return asdict(self)


def load_targets(
    path: str | pathlib.Path,
    only: list[str] | None = None,
    skip: list[str] | None = None,
) -> list[TargetEndpoint]:
    """Read the target fleet description."""
    doc = yaml.safe_load(pathlib.Path(path).read_text()) or {}
    endpoints: list[TargetEndpoint] = []
    for entry in doc.get("targets") or []:
        name = entry["name"]
        if only and name not in only:
            continue
        if skip and name in skip:
            continue
        endpoints.append(
            TargetEndpoint(
                name=name,
                host=entry.get("host", "127.0.0.1"),
                port=int(entry["port"]),
                lang=entry.get("lang", ""),
                framework=entry.get("framework", ""),
            )
        )
    if not endpoints:
        raise ValueError(f"no targets selected from {path}")
    return endpoints
