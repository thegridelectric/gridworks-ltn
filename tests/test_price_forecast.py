"""The LTN reads its request's prices off the price forecast word: the
slots from the request's own, in USD/MWh."""

import pytest

from gwltn.flo_request import PriceForecastMissesSlot, price_usd_mwh_from
from gwltn.sema.enums import MarketPriceUnit, MarketProductName
from gwltn.sema.types import PriceForecast

H = 3600
START = 1_762_178_400  # an hour boundary


def forecast(hours: int) -> PriceForecast:
    return PriceForecast(
        from_g_node_alias="d1.price",
        market_maker_alias="d1.isone.ct.newhaven",
        product_name=MarketProductName.rt60gate5,
        forecast_uid="0b6f4c1e-5a3d-4e9b-8f27-6c1d2e3f4a5b",
        created_ms=START * 1000,
        slot_start_s=[START + i * H for i in range(hours)],
        price_unit=MarketPriceUnit.USDPerMWh,
        price_x1000_list=[100_000 + 1000 * i for i in range(hours)],
    )


def test_the_prices_run_from_the_requests_slot() -> None:
    assert price_usd_mwh_from(forecast(5), START + 2 * H) == [102.0, 103.0, 104.0]


def test_the_first_slot_gives_the_whole_forecast() -> None:
    assert price_usd_mwh_from(forecast(3), START) == [100.0, 101.0, 102.0]


def test_a_slot_the_forecast_lacks_is_refused() -> None:
    with pytest.raises(PriceForecastMissesSlot, match="no slot starting at"):
        price_usd_mwh_from(forecast(3), START + 3 * H)
    with pytest.raises(PriceForecastMissesSlot, match="no slot starting at"):
        price_usd_mwh_from(forecast(3), START - H)
