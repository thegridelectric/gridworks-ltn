"""The LTN's request to its FLO: one flo.params built from the house's
facts (the ops word, the layout's water store, the operating status, the
forecast and the store's measured state)."""

from pathlib import Path
from typing import NamedTuple, Optional, Sequence

from gwltn.market import MARKET_SLOT_S
from gwltn.sema.enums import SeasonalStorageMode, WeatherForecastFidelity
from gwltn.sema.property_format import LeftRightDot, UTCMilliseconds, UTCSeconds
from gwltn.sema.types import (
    FloParams,
    FloPreviousRun,
    HeatingCurve,
    OperationalParams,
    PriceForecast,
    WaterStore,
)
from gwltn.weather_source import FORECAST_HOURS, ForecastPair, HourlyForecast

MAX_HORIZON_HOURS = 48
STEP_MINUTES = 60

# The market's price bounds. No word states them yet; the MarketMaker's
# product word retires these two constants.
PRICE_MAX_USD_MWH = 2000.0
PRICE_MIN_USD_MWH = -100.0

WATER_KWH_PER_KG_K = 4.184 / 3600
# The radiator exponent; a candidate heating.curve field if houses prove
# to differ.
RSWT_RADIATOR_EXPONENT = 1.3

LoadHistory = list[tuple[int, float | None] | None]
"""The last four finished hours of one measured series, oldest first:
(hour start in UTC seconds, the value) or None for an hour with no
reading; the load regression's inputs."""


def celsius_to_fahrenheit(celsius: float) -> float:
    return celsius * (9.0 / 5.0) + 32.0


def fahrenheit_to_celsius(fahrenheit: float) -> float:
    return (fahrenheit - 32.0) * (5.0 / 9.0)


class SeasonalFillForecast(ValueError):
    """The forecast pair is a seasonal fill, so the LTN runs no FLO on it."""


class StoreState(NamedTuple):
    """The store as measured when the request is built: the three-layer
    temperatures, the thermoclines as sensor-layer counts from the top,
    and whether the heat pump is running."""

    top_f: float
    middle_f: float
    bottom_f: float
    thermocline1: int
    thermocline2: int
    hp_on: bool


class PriceForecastMissesSlot(ValueError):
    """The price forecast has no slot starting when the request does, so the
    LTN runs no FLO on it."""


def price_usd_mwh_from(prices: PriceForecast, start_unix_s: int) -> list[float]:
    """The forecast's prices in USD/MWh from the slot that starts at
    `start_unix_s` to the forecast's end, one per hourly step."""
    if start_unix_s not in prices.slot_start_s:
        raise PriceForecastMissesSlot(
            f"Price forecast {prices.forecast_uid} has no slot starting at {start_unix_s}; "
            f"its slots run {prices.slot_start_s[0]} to {prices.slot_start_s[-1]}."
        )
    first = prices.slot_start_s.index(start_unix_s)
    return [x / 1000 for x in prices.price_x1000_list[first:]]


def previous_run_ends_at(run: FloPreviousRun) -> int:
    """When the run's path's first step ends: the start of the slot the run
    is the previous run for."""
    return run.path.start_unix_s + run.path.step_duration_minutes[0] * 60


def previous_run_for(
    run: Optional[FloPreviousRun], start_unix_s: int
) -> Optional[FloPreviousRun]:
    """The run when its first step ends at `start_unix_s`, else nothing: a
    run from any other slot is no previous run for this one."""
    if run is None or previous_run_ends_at(run) != start_unix_s:
        return None
    return run


def previous_price_usd_mwh(run: FloPreviousRun) -> float:
    """The run's next-slot price as the request states it: USD per MWh."""
    return run.next_slot_price_x1000 / 1000


def save_previous_run(file: Path, run: FloPreviousRun) -> None:
    """The run on disk as its word."""
    file.write_bytes(run.to_bytes())


def load_previous_run(file: Path) -> Optional[FloPreviousRun]:
    """The run saved by `save_previous_run`, or nothing when there is none."""
    if not file.exists():
        return None
    return FloPreviousRun.from_bytes(file.read_bytes())


def next_slot_start_s(now_s: float) -> int:
    """The start of the market slot after the one `now_s` is in, in UTC
    seconds: whole slots of the epoch, so a clock change in the plant's
    timezone does not move it."""
    return (int(now_s) // MARKET_SLOT_S + 1) * MARKET_SLOT_S


def seconds_to_slot_start(now_s: float) -> int:
    """Whole seconds from `now_s` to the start of the next market slot."""
    return next_slot_start_s(now_s) - int(now_s)


def live_forecast(forecast: ForecastPair) -> ForecastPair:
    """The pair itself when every series is live or stored; a seasonal
    fill is refused."""
    filled = [
        s.quantity.value
        for s in forecast.message.series_list
        if s.fidelity is WeatherForecastFidelity.SeasonalTemplate
    ]
    if filled:
        raise SeasonalFillForecast(
            f"Forecast {forecast.message.forecast_uid} on {forecast.message.bundle_name} "
            f"is a seasonal fill ({', '.join(filled)})"
        )
    return forecast


def baseline_load_kwh(curve: HeatingCurve, weather: HourlyForecast) -> list[float]:
    """The house's hourly heat load from the heating curve's baseline
    coefficients alone: the forecast with no measured history behind it."""
    alpha = curve.baseline_alpha_times10 / 10
    beta = curve.baseline_beta_times100 / 100
    gamma = curve.baseline_gamma_ex6 / 1e6
    return [
        max(0.0, alpha + beta * oat + gamma * ws * (65 - oat))
        for oat, ws in zip(weather.oat_f, weather.wind_speed_mph, strict=True)
    ]


def load_forecast_kwh(
    curve: HeatingCurve,
    weather: HourlyForecast,
    t_room_f: float,
    last_four_dist_kwh: LoadHistory,
    last_four_oat_f: LoadHistory,
) -> list[float]:
    """The house's hourly heat load from the heating curve's regression,
    fed by the last four hours of distribution energy and outdoor
    temperature and rolled forward hour by hour; the baseline when either
    history is empty."""
    dist_kwh: list[float | None] = [
        None if item is None else item[1] for item in last_four_dist_kwh
    ][-4:]
    oat_f: list[float | None] = [
        None if item is None else item[1] for item in last_four_oat_f
    ][-4:]
    if not any(v is not None for v in dist_kwh) or not any(
        v is not None for v in oat_f
    ):
        load = baseline_load_kwh(curve, weather)
        return [round(x, 2) for x in load]

    alpha = curve.alpha_ex6 / 1e6
    beta = curve.beta_ex6 / 1e6
    gamma = curve.gamma_ex6 / 1e6
    delta = curve.delta_ex6 / 1e6
    epsilon = curve.epsilon_ex6 / 1e6
    zeta = curve.zeta_ex6 / 1e6
    eta = curve.eta_ex6 / 1e6
    energy_ratio = curve.rho_times100 / 100

    load_window: list[float | None] = [
        None if v is None else energy_ratio * v for v in dist_kwh
    ]
    oat_window: list[float | None] = oat_f
    load: list[float] = []
    for oat, ws in zip(weather.oat_f, weather.wind_speed_mph, strict=True):
        delta_t = max(0, t_room_f - oat)
        # Solar irradiance is not in the weather forecast word yet; the
        # delta term is zero until weather.forecast gets a solar field.
        solar_w_m2 = 0
        known_load = [v for v in load_window if v is not None]
        prev_load = known_load[-1]
        prev_load_average_4_hours = sum(known_load) / len(known_load)
        known_oat = [v for v in oat_window if v is not None]
        prev_oat_average_4_hours = sum(known_oat) / len(known_oat) if known_oat else 0.0
        load.append(
            max(
                0,
                alpha
                + beta * delta_t
                + gamma * ws * delta_t
                + delta * solar_w_m2
                + epsilon * prev_oat_average_4_hours
                + zeta * prev_load
                + eta * prev_load_average_4_hours,
            )
        )
        load_window = [*load_window, load[-1]][-4:]
        oat_window = [*oat_window, oat][-4:]
    return [round(x, 2) for x in load]


def adjust_load_for_buffer(
    load_kwh: Sequence[float], buffer_available_kwh: float
) -> list[float]:
    """The load with the buffer's available energy taken off the first
    hours (or, when the buffer is short, added to the first)."""
    load = list(load_kwh)
    remaining = buffer_available_kwh
    if remaining < 0:
        load[0] += -remaining
    else:
        i = 0
        while remaining > 0 and i < len(load):
            taken = min(remaining, load[i])
            load[i] -= taken
            remaining -= taken
            i += 1
    return [round(x, 2) for x in load]


def rswt_forecast_f(
    curve: HeatingCurve, load_kwh: Sequence[float], t_room_f: float
) -> list[float]:
    """The required source water temperature per hour: the radiator law
    scaled from the heating curve's design-day point, plus the water's
    half-drop across the emitters at the curve's mass flow."""
    n = RSWT_RADIATOR_EXPONENT
    cp = WATER_KWH_PER_KG_K
    mdot = float(curve.mass_flow_kg_h)
    q_dd = float(curve.dd_power_kw)
    t_supply_dd_c = fahrenheit_to_celsius(float(curve.dd_rswt_f))
    t_room_c = fahrenheit_to_celsius(t_room_f)
    t_room_dd_c = fahrenheit_to_celsius(float(curve.dd_room_temp_f))
    rad_scale = t_supply_dd_c - t_room_dd_c - q_dd / (2 * mdot * cp)
    return [
        round(
            celsius_to_fahrenheit(
                t_room_c + rad_scale * (q / q_dd) ** (1 / n) + q / (2 * mdot * cp)
            ),
            2,
        )
        for q in load_kwh
    ]


def build_flo_params(
    *,
    ops: OperationalParams,
    water_store: WaterStore,
    storage_mode: SeasonalStorageMode,
    forecast: ForecastPair,
    now_s: float,
    horizon_hours: int,
    prices: PriceForecast,
    store: StoreState,
    buffer_available_kwh: float,
    t_room_f: float,
    last_four_dist_kwh: LoadHistory,
    last_four_oat_f: LoadHistory,
    g_node_alias: LeftRightDot,
    start_unix_s: UTCSeconds,
    created_ms: UTCMilliseconds,
    previous: Optional[FloPreviousRun] = None,
) -> FloParams:
    """The request for one run: the horizon is the shortest of what was
    asked, the cap, the forecast and the prices; the store modeled is the
    whole store in AllTanks and one tank in BufferOnly."""
    weather = live_forecast(forecast).next_hours(FORECAST_HOURS, now_s)
    price_usd_mwh = price_usd_mwh_from(prices, start_unix_s)
    horizon = min(
        horizon_hours,
        MAX_HORIZON_HOURS,
        len(weather.time),
        len(price_usd_mwh),
    )
    weather = HourlyForecast(
        time=weather.time[:horizon],
        oat_f=weather.oat_f[:horizon],
        wind_speed_mph=weather.wind_speed_mph[:horizon],
    )
    load = load_forecast_kwh(
        ops.heating_curve, weather, t_room_f, last_four_dist_kwh, last_four_oat_f
    )
    tanks_modeled = (
        water_store.total_store_tanks
        if storage_mode is SeasonalStorageMode.AllTanks
        else 1
    )
    return FloParams(
        g_node_alias=g_node_alias,
        created_ms=created_ms,
        start_unix_s=start_unix_s,
        step_duration_minutes=[STEP_MINUTES] * horizon,
        price_usd_mwh_list=price_usd_mwh[:horizon],
        oat_f_list=[float(t) for t in weather.oat_f],
        load_kwh_list=adjust_load_for_buffer(load, buffer_available_kwh),
        rswt_f_list=rswt_forecast_f(ops.heating_curve, load, t_room_f),
        weather_forecast_id=forecast.message.forecast_uid,
        price_forecast_id=prices.forecast_uid,
        seasonal_storage_mode=storage_mode,
        tanks_modeled=tanks_modeled,
        gallons_per_tank=water_store.gallons_per_tank,
        temp_sensors_per_tank=water_store.temp_sensors_per_tank,
        max_tank_temp_f=float(ops.heating_curve.max_ewt_f),
        initial_top_temp_f=float(store.top_f),
        initial_middle_temp_f=float(store.middle_f),
        initial_bottom_temp_f=float(store.bottom_f),
        initial_thermocline1=store.thermocline1,
        initial_thermocline2=store.thermocline2,
        hp_currently_on=store.hp_on,
        hp_max_kw_el=ops.hp_max_kw_el,
        hp_turn_on_minutes=ops.hp_turn_on_minutes,
        cop_intercept=ops.cop_curve.intercept,
        cop_lwt_minus_oat_coeff=ops.cop_curve.lwt_minus_oat_coeff,
        price_max_usd_mwh=PRICE_MAX_USD_MWH,
        price_min_usd_mwh=PRICE_MIN_USD_MWH,
        previous_optimal_path=previous.path if previous else None,
        previous_estimate_elec_usd_mwh_now=previous_price_usd_mwh(previous)
        if previous
        else None,
        tuning=ops.flo_tuning,
    )
