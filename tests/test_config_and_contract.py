"""Campaign config, target manifest, and contract consistency.

These are the checks that catch a drifting fleet: a target added to
targets.yaml but not to compose, a port collision, a report schema that no
longer matches what the oracle reads.
"""

import json
import pathlib

import pytest
import yaml

from chimera.config import CampaignConfig, load_targets

ROOT = pathlib.Path(__file__).resolve().parent.parent
TARGETS = ROOT / "targets"


class _ComposeLoader(yaml.SafeLoader):
    """Compose's override tags (`!reset`, `!override`) are not plain YAML.

    They are Compose-specific merge directives. For these tests only the keys
    and values matter, so the tags are read as their underlying node.
    """


def _passthrough(loader, node):
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    return loader.construct_mapping(node)


for _tag in ("!reset", "!override"):
    _ComposeLoader.add_constructor(_tag, _passthrough)


def _load_compose(path: pathlib.Path) -> dict:
    return yaml.load(path.read_text(), Loader=_ComposeLoader)


@pytest.fixture(scope="module")
def manifest():
    return yaml.safe_load((TARGETS / "targets.yaml").read_text())["targets"]


def test_default_campaign_loads():
    config = CampaignConfig.load(ROOT / "campaign.yaml")
    assert config.packs
    assert config.canary_name and config.canary_value
    assert 0.0 <= config.mutate_probability <= 1.0
    assert 0.0 <= config.depth_bias <= 1.0


def test_unknown_config_key_is_rejected(tmp_path):
    """A typo'd key must fail loudly, not be silently ignored for a whole run."""
    bad = tmp_path / "c.yaml"
    bad.write_text("name: x\niterationz: 100\n")
    with pytest.raises(ValueError, match="unknown campaign config keys"):
        CampaignConfig.load(bad)


def test_fleet_is_twenty_targets_across_eight_languages(manifest):
    assert len(manifest) == 20
    assert len({t["lang"] for t in manifest}) == 8


def test_ports_are_unique(manifest):
    ports = [t["port"] for t in manifest]
    assert len(ports) == len(set(ports)), "duplicate port in targets.yaml"


def test_names_are_unique(manifest):
    names = [t["name"] for t in manifest]
    assert len(names) == len(set(names))


def test_every_target_has_a_directory_and_dockerfile(manifest):
    for target in manifest:
        directory = TARGETS / target["name"]
        assert directory.is_dir(), f"missing directory for {target['name']}"
        assert (directory / "Dockerfile").is_file(), f"missing Dockerfile for {target['name']}"


def test_every_target_declares_its_parser(manifest):
    """`parser` is the unit of comparison; a target without one cannot be read."""
    for target in manifest:
        assert target.get("parser"), f"{target['name']} declares no parser"


def test_both_compose_files_cover_every_target(manifest):
    bridge = _load_compose(TARGETS / "compose.yaml")["services"]
    host = _load_compose(TARGETS / "compose.host.yaml")["services"]
    names = {t["name"] for t in manifest}
    assert set(bridge) == names, "compose.yaml is out of step with targets.yaml"
    assert set(host) == names, "compose.host.yaml is out of step with targets.yaml"


def test_host_override_sets_matching_port(manifest):
    """The host override must bind the same port the manifest advertises."""
    host = _load_compose(TARGETS / "compose.host.yaml")["services"]
    for target in manifest:
        declared = str(host[target["name"]]["environment"]["PORT"])
        assert declared == str(target["port"]), (
            f"{target['name']}: host override binds {declared}, "
            f"manifest says {target['port']}"
        )


def test_bridge_compose_publishes_the_manifest_port(manifest):
    bridge = _load_compose(TARGETS / "compose.yaml")["services"]
    for target in manifest:
        published = bridge[target["name"]]["ports"]
        assert any(f":{target['port']}:" in str(p) for p in published), (
            f"{target['name']}: compose.yaml does not publish {target['port']}"
        )


def test_loader_filters(manifest):
    only = load_targets(TARGETS / "targets.yaml", only=["py-flask"])
    assert [e.name for e in only] == ["py-flask"]

    skipped = load_targets(TARGETS / "targets.yaml", skip=["py-flask"])
    assert "py-flask" not in [e.name for e in skipped]
    assert len(skipped) == 19


def test_loader_raises_when_filter_matches_nothing():
    with pytest.raises(ValueError, match="no targets selected"):
        load_targets(TARGETS / "targets.yaml", only=["does-not-exist"])


def test_report_schema_requires_what_the_oracle_reads():
    """The oracle branches on `fields` and `parse_error`; the schema must
    require both, or a target could omit them and be scored as accept_empty."""
    schema = json.loads((TARGETS / "_contract" / "report.schema.json").read_text())
    required = set(schema["required"])
    assert {"target", "fields", "parse_error", "parser"} <= required

    field_schema = schema["properties"]["fields"]["items"]
    assert {"name", "value", "kind"} <= set(field_schema["required"])
