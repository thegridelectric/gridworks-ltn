"""The LTN's regression inputs: the four-hour histories it keeps for the
load forecast, rolled slot by slot."""

from gwltn.config import GwltnSettings
from gwltn.ltn_actor import LtnActor, roll_history
from gwltn.names import LAST_HOUR_DIST_ENERGY
from gwltn.weather_source import utc_seconds
from tests.test_flo_request import live_pair

HOUR_S = 3600
FORECAST_START_S = utc_seconds("2026-10-18T21:00:00Z")  # the fixture's FirstSliceStart


def test_four_consecutive_slots_keep_four_hours_of_dist_energy(
    settings: GwltnSettings,
) -> None:
    actor = LtnActor(settings=settings)
    actor.latest_channel_values[LAST_HOUR_DIST_ENERGY] = 2500
    slots = [FORECAST_START_S + i * HOUR_S for i in range(1, 5)]
    for slot_start_s in slots:
        actor.update_dist_kwh_history(slot_start_s)
    assert actor.last_four_dist_kwh == [(s - HOUR_S, 2.5) for s in slots]


def test_a_fifth_slot_drops_the_oldest_hour() -> None:
    history = []
    slots = [FORECAST_START_S + i * HOUR_S for i in range(1, 6)]
    for s in slots:
        history = roll_history(history, s, (s - HOUR_S, 2.5))
    assert [item[0] for item in history if item] == [s - HOUR_S for s in slots[1:]]


def test_a_repeated_slot_replaces_its_hour() -> None:
    history = roll_history([], FORECAST_START_S, (FORECAST_START_S - HOUR_S, None))
    history = roll_history(history, FORECAST_START_S, (FORECAST_START_S - HOUR_S, 2.5))
    assert history == [(FORECAST_START_S - HOUR_S, 2.5)]


def test_oat_history_fills_when_the_forecast_starts_at_the_slot(
    settings: GwltnSettings,
) -> None:
    """The finished hour is before the forecast's first slice; the nearest
    slice stands in for it rather than leaving the hour empty."""
    actor = LtnActor(settings=settings)
    actor.weather_forecast = live_pair()
    actor.update_oat_f_history(FORECAST_START_S)
    first_slice_oat_f = live_pair().next_hours(1, FORECAST_START_S - 1).oat_f[0]
    assert actor.last_four_oat_f == [(FORECAST_START_S - HOUR_S, first_slice_oat_f)]
