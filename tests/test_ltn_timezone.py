"""The LTN's zone is the tariff's zone, read from the operational params it
loads, the same place the scada reads it; there is no LTN setting for it."""

import json
from pathlib import Path

from gwltn.config import GwltnSettings
from gwltn.ltn_actor import LtnActor
from tests.conftest import CONFIG


def test_ltn_zone_is_the_tariff_zone(tmp_path: Path, settings: GwltnSettings) -> None:
    ops = json.loads((CONFIG / "gw.house0.willow.operational.params.json").read_text())
    ops["Tariff"]["TimezoneStr"] = "America/Chicago"
    ops_path = tmp_path / "operational-params.json"
    ops_path.write_text(json.dumps(ops))
    settings.operational_params = ops_path
    actor = LtnActor(settings=settings)
    assert actor.timezone.zone == "America/Chicago"
    assert actor.contract_handler.timezone is actor.timezone


def test_ltn_settings_have_no_timezone() -> None:
    assert "timezone_str" not in GwltnSettings.model_fields
