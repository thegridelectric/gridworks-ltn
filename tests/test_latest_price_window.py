"""The maker's latest.price clears the LTN's bid only in the first seconds
of the slot it bid on, on the plant clock. A price later in the hour
leaves the bid uncleared and no contract energy decided."""

import uuid

import pytest

from gwltn.clock import ManualClock
from gwltn.config import GwltnSettings
from gwltn.ltn_actor import LtnActor
from gwltn.market import LATEST_PRICE_WINDOW_S, market_slot_name
from gwltn.sema.enums import MarketPriceUnit, MarketQuantityUnit
from gwltn.sema.types import Bid, LatestPrice, PriceQuantityUnitless
from tests.test_flo_request import START_S

QUANTITY_X1000 = 5_000


def actor_with_a_bid(settings: GwltnSettings, now_s: float) -> LtnActor:
    actor = LtnActor(settings=settings, clock=ManualClock(now_s))
    actor.contract_handler.latest_bid = Bid(
        bidder_alias=actor.alias,
        market_slot_name=market_slot_name(actor.ops, START_S),
        pq_pairs=[
            PriceQuantityUnitless(price_x1000=30_000, quantity_x1000=QUANTITY_X1000)
        ],
        injection_is_positive=True,
        price_unit=MarketPriceUnit.USDPerMWh,
        quantity_unit=MarketQuantityUnit.AvgkW,
        signed_market_fee_txn="BogusAlgoSignature",
    )
    return actor


def price(actor: LtnActor) -> LatestPrice:
    return LatestPrice(
        from_g_node_alias=actor.ops.market_maker_alias,
        price_times1000=20_000,
        price_unit=MarketPriceUnit.USDPerMWh,
        market_slot_name=market_slot_name(actor.ops, START_S),
        message_id=str(uuid.uuid4()),
    )


@pytest.mark.parametrize("seconds_after_slot_start", [0, 3, LATEST_PRICE_WINDOW_S])
def test_a_price_at_the_slot_start_clears_the_bid(
    settings: GwltnSettings, seconds_after_slot_start: int
) -> None:
    actor = actor_with_a_bid(settings, START_S + seconds_after_slot_start)
    actor.process_latest_price(price(actor))
    assert actor.contract_handler.next_contract_energy_wh == QUANTITY_X1000


@pytest.mark.parametrize(
    "seconds_after_slot_start",
    [LATEST_PRICE_WINDOW_S + 1, 7 * 60 + 3, 10 * 60 + 10, 3600 - 1],
)
def test_a_price_later_in_the_slot_leaves_the_bid_uncleared(
    settings: GwltnSettings, seconds_after_slot_start: int
) -> None:
    actor = actor_with_a_bid(settings, START_S + seconds_after_slot_start)
    actor.process_latest_price(price(actor))
    assert actor.contract_handler.next_contract_energy_wh is None
    assert actor.contract_handler.latest_bid is not None


def test_a_price_before_the_slot_discards_the_bid(settings: GwltnSettings) -> None:
    actor = actor_with_a_bid(settings, START_S - 15 * 60)
    actor.process_latest_price(price(actor))
    assert actor.contract_handler.latest_bid is None
    assert actor.contract_handler.next_contract_energy_wh is None
