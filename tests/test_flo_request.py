"""The LTN's flo.params is built from the house's facts: the ops word, the
layout's water store, the operating status and a live forecast."""

from pathlib import Path
from typing import Any

import pytest

from gwltn.flo_request import (
    MAX_HORIZON_HOURS,
    PRICE_MAX_USD_MWH,
    PRICE_MIN_USD_MWH,
    PriceForecastMissesSlot,
    SeasonalFillForecast,
    StoreState,
    adjust_load_for_buffer,
    baseline_load_kwh,
    build_flo_params,
    load_forecast_kwh,
    load_previous_run,
    next_slot_start_s,
    previous_run_for,
    rswt_forecast_f,
    save_previous_run,
    seconds_to_slot_start,
)
from gwltn.sema.enums import (
    MarketPriceUnit,
    MarketProductName,
    MarketQuantityUnit,
    SeasonalStorageMode,
    WeatherForecastFidelity,
)
from gwltn.sema.types import (
    FloOptimalPath,
    FloPreviousRun,
    OperationalParams,
    PriceForecast,
    PriceQuantityUnitless,
    WaterStore,
    WeatherForecast,
    WeatherForecastBundleGt,
)
from gwltn.weather_source import ForecastPair, HourlyForecast, utc_seconds
from tests.weather_fixtures import bundle_dict, forecast_dict

CONFIG = Path(__file__).resolve().parent / "config"
ALIAS = "d1.isone.ct.newhaven.willow1"
HORIZON = 48
START_S = utc_seconds("2026-10-18T22:00:00Z")
NOW_S = START_S - 1200
AVERAGE_ZONE_TEMP_F = 68.0
STORE = StoreState(
    top_f=160.0,
    middle_f=130.0,
    bottom_f=95.0,
    thermocline1=2,
    thermocline2=5,
    hp_on=False,
)


def price_forecast(hours: int = HORIZON, first_slot_s: int = START_S) -> PriceForecast:
    return PriceForecast(
        from_g_node_alias="d1.price",
        market_maker_alias="d1.isone.ct.newhaven",
        product_name=MarketProductName.rt60gate5,
        forecast_uid="0b6f4c1e-5a3d-4e9b-8f27-6c1d2e3f4a5b",
        created_ms=NOW_S * 1000,
        slot_start_s=[first_slot_s + i * 3600 for i in range(hours)],
        price_unit=MarketPriceUnit.USDPerMWh,
        price_x1000_list=[100_000 + 1000 * i for i in range(hours)],
    )


def ops() -> OperationalParams:
    return OperationalParams.from_bytes(
        (CONFIG / "gw.house0.willow.operational.params.json").read_bytes()
    )


def three_tanks() -> WaterStore:
    return WaterStore(
        total_store_tanks=3, gallons_per_tank=120, temp_sensors_per_tank=3
    )


def live_pair() -> ForecastPair:
    return ForecastPair(
        message=WeatherForecast.from_dict(forecast_dict()),
        bundle=WeatherForecastBundleGt.from_dict(bundle_dict()),
    )


def build(**overrides):
    kwargs: dict[str, Any] = dict(
        ops=ops(),
        water_store=three_tanks(),
        storage_mode=SeasonalStorageMode.AllTanks,
        forecast=live_pair(),
        now_s=NOW_S,
        horizon_hours=HORIZON,
        store=STORE,
        buffer_available_kwh=0.0,
        t_room_f=AVERAGE_ZONE_TEMP_F,
        last_four_dist_kwh=[],
        last_four_oat_f=[],
        g_node_alias=ALIAS,
        start_unix_s=START_S,
        created_ms=NOW_S * 1000,
    )
    kwargs.update(overrides)
    if "prices" not in kwargs:
        kwargs["prices"] = price_forecast(first_slot_s=kwargs["start_unix_s"])
    return build_flo_params(**kwargs)


def test_the_request_is_the_houses_facts() -> None:
    o = ops()
    pair = live_pair()
    params = build()
    assert params.g_node_alias == ALIAS
    assert params.start_unix_s == START_S
    assert params.weather_forecast_id == pair.message.forecast_uid
    assert params.tanks_modeled == 3
    assert params.gallons_per_tank == 120
    assert params.temp_sensors_per_tank == 3
    assert params.hp_max_kw_el == o.hp_max_kw_el
    assert params.hp_turn_on_minutes == o.hp_turn_on_minutes
    assert params.max_tank_temp_f == o.heating_curve.max_ewt_f
    assert (params.cop_intercept, params.cop_lwt_minus_oat_coeff) == (
        o.cop_curve.intercept,
        o.cop_curve.lwt_minus_oat_coeff,
    )
    assert params.tuning == o.flo_tuning
    assert (params.price_max_usd_mwh, params.price_min_usd_mwh) == (
        PRICE_MAX_USD_MWH,
        PRICE_MIN_USD_MWH,
    )
    assert params.step_duration_minutes == [60] * HORIZON
    assert params.oat_f_list == pair.next_hours(HORIZON, NOW_S).oat_f
    assert params.price_usd_mwh_list[0] == 100.0
    assert params.price_usd_mwh_list[-1] == 100.0 + HORIZON - 1
    assert params.price_forecast_id == price_forecast().forecast_uid
    assert len(params.load_kwh_list) == len(params.rswt_f_list) == HORIZON
    assert (
        params.initial_top_temp_f,
        params.initial_thermocline2,
        params.hp_currently_on,
    ) == (160.0, 5, False)
    assert (
        params.previous_optimal_path is None
        and params.previous_estimate_elec_usd_mwh_now is None
    )
    assert params.to_dict()["TypeName"] == "flo.params"


def test_buffer_only_models_one_tank() -> None:
    params = build(
        storage_mode=SeasonalStorageMode.BufferOnly,
        store=STORE._replace(thermocline1=1, thermocline2=2),
    )
    assert params.tanks_modeled == 1
    assert params.seasonal_storage_mode is SeasonalStorageMode.BufferOnly


def test_the_horizon_is_the_shortest_of_asked_cap_forecast_and_prices() -> None:
    assert len(build(horizon_hours=96).step_duration_minutes) == MAX_HORIZON_HOURS
    assert len(build(prices=price_forecast(hours=10)).step_duration_minutes) == 10
    assert len(build(horizon_hours=6).oat_f_list) == 6


def test_the_prices_start_at_the_requests_slot() -> None:
    params = build(
        prices=price_forecast(hours=HORIZON + 2, first_slot_s=START_S - 2 * 3600)
    )
    assert params.price_usd_mwh_list[0] == 102.0
    assert len(params.price_usd_mwh_list) == HORIZON


def test_a_forecast_without_the_requests_slot_is_refused() -> None:
    with pytest.raises(PriceForecastMissesSlot, match="no slot starting at"):
        build(prices=price_forecast(first_slot_s=START_S + 3600))


def test_a_seasonal_fill_is_refused() -> None:
    live = live_pair()
    message = live.message.to_dict()
    message["SeriesList"][0]["Fidelity"] = (
        WeatherForecastFidelity.SeasonalTemplate.value
    )
    pair = ForecastPair(message=WeatherForecast.from_dict(message), bundle=live.bundle)
    with pytest.raises(SeasonalFillForecast, match="Temperature"):
        build(forecast=pair)


def test_the_buffers_energy_comes_off_the_first_hours() -> None:
    assert adjust_load_for_buffer([2.5, 2.5, 2.5], 0.0) == [2.5, 2.5, 2.5]
    assert adjust_load_for_buffer([2.5, 2.5, 2.5], 3.0) == [0.0, 2.0, 2.5]
    assert adjust_load_for_buffer([2.5, 2.5, 2.5], -1.0) == [3.5, 2.5, 2.5]


def test_the_load_is_the_baseline_without_a_history() -> None:
    curve = ops().heating_curve  # baseline 5.5 - 0.10 * oat
    weather = HourlyForecast(
        time=[1, 2, 3], oat_f=[30.0, 30.0, 30.0], wind_speed_mph=[0.0, 0.0, 0.0]
    )
    assert baseline_load_kwh(curve, weather) == [2.5, 2.5, 2.5]
    assert load_forecast_kwh(curve, weather, AVERAGE_ZONE_TEMP_F, [], []) == [
        2.5,
        2.5,
        2.5,
    ]
    with_oat_only = load_forecast_kwh(
        curve, weather, AVERAGE_ZONE_TEMP_F, [], [(0, 30.0)]
    )
    assert with_oat_only == [2.5, 2.5, 2.5]


def test_the_load_rolls_the_regression_forward_with_a_history() -> None:
    curve = ops().heating_curve
    weather = HourlyForecast(time=[1, 2], oat_f=[30.0, 30.0], wind_speed_mph=[0.0, 0.0])
    load = load_forecast_kwh(
        curve, weather, AVERAGE_ZONE_TEMP_F, [(0, 2.0)], [(0, 30.0)]
    )
    assert len(load) == 2 and all(x >= 0 for x in load)
    assert load != baseline_load_kwh(curve, weather)


def test_the_design_day_anchor_returns_its_own_rswt() -> None:
    curve = ops().heating_curve
    assert rswt_forecast_f(curve, [curve.dd_power_kw], float(curve.dd_room_temp_f)) == [
        float(curve.dd_rswt_f)
    ]


def previous_run() -> FloPreviousRun:
    """A run from the slot before START_S that cleared at 3 kW."""
    return FloPreviousRun(
        path=FloOptimalPath(
            start_unix_s=START_S - 3600,
            step_duration_minutes=[60, 60],
            hp_avg_w_list=[3000, 0],
            store_wh_list=[20000, 18000],
        ),
        cleared_pair_index=1,
        cleared_pair=PriceQuantityUnitless(price_x1000=150000, quantity_x1000=3000),
        price_unit=MarketPriceUnit.USDPerMWh,
        quantity_unit=MarketQuantityUnit.AvgkW,
        next_slot_price_x1000=101500,
        created_ms=(START_S - 3540) * 1000,
    )


def test_a_previous_run_is_handed_on_in_the_requests_units() -> None:
    run = previous_run()
    params = build(previous=run)
    assert params.previous_optimal_path == run.path
    assert params.previous_estimate_elec_usd_mwh_now == 101.5


def test_a_previous_run_is_only_for_the_slot_its_first_step_ends_at() -> None:
    run = previous_run()
    assert previous_run_for(run, START_S) == run
    assert previous_run_for(run, START_S + 3600) is None
    assert previous_run_for(None, START_S) is None


def test_a_previous_run_survives_the_disk_as_its_word(tmp_path: Path) -> None:
    run = previous_run()
    file = tmp_path / "previous_run.json"
    assert load_previous_run(file) is None
    save_previous_run(file, run)
    assert FloPreviousRun.from_bytes(file.read_bytes()).type_name == "flo.previous.run"
    assert load_previous_run(file) == run


def test_the_next_slot_is_the_next_whole_hour_of_the_epoch() -> None:
    assert next_slot_start_s(START_S - 180) == START_S
    assert next_slot_start_s(START_S) == START_S + 3600
    assert seconds_to_slot_start(START_S - 180) == 180
    assert seconds_to_slot_start(START_S) == 3600
    assert seconds_to_slot_start(START_S - 0.5) == 1


def test_the_slot_does_not_move_at_a_clock_change() -> None:
    """At 01:57 EDT on 2026-11-01 the next hour on the wall is 01:00 EST,
    one slot later in the epoch; a local-time hour would name 02:00 EST
    (07:00Z) and the bid would miss the price. Spring forward the same."""
    assert next_slot_start_s(utc_seconds("2026-11-01T05:57:00Z")) == utc_seconds(
        "2026-11-01T06:00:00Z"
    )
    assert next_slot_start_s(utc_seconds("2026-03-08T06:57:00Z")) == utc_seconds(
        "2026-03-08T07:00:00Z"
    )
