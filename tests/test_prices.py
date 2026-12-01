"""Prices: use the nearest real one, keep every digit, and never guess."""
from decimal import Decimal

import pytest
import requests

from walletslip.prices import MAX_GAP, WINDOW, CoinGecko, PriceServiceBusy, PriceUnavailable

from .conftest import HOUR, NOW, FakeGecko, reply, ts

WHEN = ts('2026-10-10T09:20:00')


def test_the_nearest_recorded_price_is_used_with_every_digit(prices, gecko):
    nine = ts('2026-10-10T09:00:00')
    gecko.special = {('solana', nine): '140.000000000000000001', ('solana', nine + HOUR): '999'}
    point = prices.price_at('solana', 'usd', WHEN)
    assert (point.price, point.at, point.gap) == (Decimal('140.000000000000000001'), nine, 20 * 60)
    assert prices.price_at('solana', 'usd', nine + 31 * 60).price == Decimal('999')
    assert prices.price_at('solana', 'usd', nine).gap == 0


def test_stablecoins_use_their_real_price(prices, gecko):
    gecko.special = {('usd-coin', ts('2026-10-10T09:00:00')): '0.8774'}
    assert prices.price_at('usd-coin', 'usd', WHEN).price == Decimal('0.8774')


def test_a_gap_in_the_history_is_reported_and_never_filled_in(prices, gecko):
    nine = ts('2026-10-10T09:00:00')
    gecko.gaps = {nine + n * HOUR for n in range(-2, 4)}
    with pytest.raises(PriceUnavailable, match=f'within {MAX_GAP // 60} minutes'):
        prices.price_at('solana', 'usd', WHEN)


def test_one_request_prices_a_whole_month_and_stays_hourly(prices, gecko):
    start = (WHEN // WINDOW) * WINDOW
    for offset in (0, 5 * 86400, WINDOW - 1):
        prices.price_at('solana', 'usd', start + offset)
    [(_, params, _)] = gecko.calls
    assert 2 * 86400 < params['to'] - params['from'] < 90 * 86400            # CoinGecko's hourly range
    assert params['precision'] == 'full'
    prices.price_at('solana', 'eur', start)
    assert len(gecko.calls) == 2                                             # another currency is never mixed in


def test_window_edges_have_prices_on_both_sides(prices):
    edge = (WHEN // WINDOW) * WINDOW
    for when in (edge - 1, edge, edge + 1):
        assert prices.price_at('solana', 'usd', when).gap <= 30 * 60


def test_recent_prices_are_cached_briefly_and_old_ones_for_longer(gecko, store, monkeypatch):
    kept = []
    monkeypatch.setattr(store, 'put', lambda key, value, seconds: kept.append(seconds))
    prices = CoinGecko(store, session=gecko, sleep=lambda s: None, clock=lambda: NOW)
    prices.price_at('solana', 'usd', NOW - HOUR)
    prices.price_at('solana', 'usd', NOW - 100 * 86400)
    assert kept == [600, 30 * 86400]


def test_dates_outside_the_plan_are_not_priced(prices, gecko):
    gecko.earliest = NOW - 365 * 86400
    with pytest.raises(PriceUnavailable, match='plan does not include'):
        prices.price_at('solana', 'usd', NOW - 400 * 86400)


@pytest.mark.parametrize('days', [300, 330, 340, 350, 360, 364])
def test_a_payment_almost_a_year_old_is_priced_on_the_free_plan(prices, gecko, days):
    """CoinGecko refuses a whole range if it starts more than 365 days ago (found with real data)."""
    gecko.earliest = NOW - 365 * 86400
    point = prices.price_at('solana', 'usd', NOW - days * 86400)
    assert point.gap <= 30 * 60


def test_the_full_history_plan_is_not_limited_to_a_year(store, gecko):
    prices = CoinGecko(store, 'key', 'pro', gecko, lambda s: None, lambda: NOW)
    assert prices.price_at('solana', 'usd', ts('2023-03-11T09:20:00')).gap <= 30 * 60


@pytest.mark.parametrize('body', ['not json', '[]', '{"prices":5}', '{"prices":[]}', '{"prices":[[1,null]]}',
                                  '{"prices":[[%d,0]]}', '{"prices":[[%d,NaN]]}', '{"prices":[[%d,-5]]}',
                                  '{"prices":[[%d,"150"]]}', '{"prices":[[%d,1e9999999]]}',
                                  '{"prices":[[%d,1e-9999999]]}', '{"prices":[[%d,1.' + '1' * 60 + ']]}'])
def test_broken_answers_never_become_a_price(prices, gecko, body):
    # The time is exactly right, so only the bad price can be the reason it is refused.
    gecko.replies = [reply(body.replace('%d', str(WHEN * 1000)))] * 3
    with pytest.raises(PriceUnavailable):
        prices.price_at('solana', 'usd', WHEN)


def test_busy_answers_are_retried_then_reported(prices, gecko, waits):
    gecko.replies = [reply('{}', 429, **{'Retry-After': '7'}), reply('{}', 503)]
    assert prices.price_at('solana', 'usd', WHEN).price > 0
    assert 7 in waits
    gecko.replies = [reply('{}', 429)] * 3
    with pytest.raises(PriceServiceBusy):
        prices.price_at('solana', 'gbp', WHEN)


def test_network_errors_and_unknown_coins(prices, gecko, monkeypatch):
    gecko.replies = [reply('{}', 404)]
    with pytest.raises(PriceUnavailable, match='no price for this request'):
        prices.price_at('solana', 'usd', WHEN)

    def broken(*args, **kwargs):
        raise requests.ConnectionError('secret-detail')

    monkeypatch.setattr(gecko, 'get', broken)
    with pytest.raises(PriceServiceBusy) as error:
        prices.price_at('solana', 'usd', WHEN)
    assert 'secret-detail' not in str(error.value)


def test_a_refused_key_is_not_reported_as_an_old_date(prices, gecko):
    for status in (401, 403):
        gecko.replies = [reply({'status': {'error_code': 10002}}, status)]
        with pytest.raises(PriceServiceBusy, match='refused our API key'):
            prices.price_at('solana', 'usd', WHEN)


@pytest.mark.parametrize('body', ['[]', '5', 'null', '{"rates":[]}', '{"rates":{"usd":5}}', '{"solana":5}',
                                  '{"solana":{"usd":null}}', '{"solana":{"usd":-1}}'])
def test_odd_answers_about_today_are_reported_as_missing(prices, gecko, body):
    gecko.replies = [reply(body), reply(body)]
    assert prices.current(['solana'], 'usd') == {}
    with pytest.raises(PriceUnavailable):
        prices.usd_rate_today('kes')


@pytest.mark.parametrize('ahead', [1, 5, 120])
def test_a_payment_that_just_arrived_is_priced_when_our_clock_is_a_little_slow(prices, ahead):
    """Found with real data: this computer's clock was 3 seconds behind."""
    point = prices.price_at('solana', 'usd', NOW + ahead)
    assert point.at <= NOW and point.gap == NOW + ahead - point.at


def test_a_slow_clock_at_the_start_of_a_new_window(store, gecko):
    edge = (NOW // WINDOW) * WINDOW
    prices = CoinGecko(store, session=gecko, sleep=lambda s: None, clock=lambda: edge - 3)
    assert prices.price_at('solana', 'usd', edge + 2).gap == 3602  # the last price was an hour before the edge
    assert gecko.calls[0][1]['from'] < gecko.calls[0][1]['to']


def test_the_future_has_no_price(prices, gecko):
    with pytest.raises(PriceUnavailable, match='future'):
        prices.price_at('solana', 'usd', NOW + 121)
    assert gecko.calls == []


@pytest.mark.parametrize('plan, key, root, header', [
    ('none', '', 'https://api.coingecko.com/', None),
    ('demo', 'k1', 'https://api.coingecko.com/', 'x-cg-demo-api-key'),
    ('pro', 'k2', 'https://pro-api.coingecko.com/', 'x-cg-pro-api-key')])
def test_each_plan_uses_its_own_address_and_header(store, plan, key, root, header):
    gecko = FakeGecko()
    CoinGecko(store, key, plan, gecko, lambda s: None, lambda: NOW).price_at('solana', 'usd', WHEN)
    [(url, params, headers)] = gecko.calls
    assert url.startswith(root) and (headers.get(header) == key if header else 'x-cg' not in str(headers))
    assert not key or key not in url + str(params)                           # never put the key in the link


@pytest.mark.parametrize('key, plan', [('k', 'none'), ('', 'pro'), ('', 'demo'), ('k', 'gold')])
def test_a_key_and_plan_must_match(store, key, plan):
    with pytest.raises(ValueError):
        CoinGecko(store, key, plan)


def test_calls_are_spaced_out(gecko, store):
    waits, now = [], [NOW]

    def sleep(seconds):
        waits.append(seconds)
        now[0] += seconds

    prices = CoinGecko(store, session=gecko, sleep=sleep, clock=lambda: now[0])
    prices.price_at('solana', 'usd', WHEN)
    prices.price_at('solana', 'eur', WHEN)
    assert waits == [6.0]


def test_todays_prices_and_rates(prices, gecko):
    assert prices.current(['solana', 'usd-coin', 'solana'], 'usd') == {'solana': Decimal('150.123456789'),
                                                                       'usd-coin': Decimal('0.9998')}
    assert prices.current([], 'usd') == {}
    assert prices.usd_rate_today('kes') == Decimal('129.2')
    with pytest.raises(PriceUnavailable):
        prices.usd_rate_today('tzs')
    assert len(gecko.calls) == 2                                             # both answers were cached
