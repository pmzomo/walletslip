"""Kenyan shillings: the Central Bank of Kenya's rate for the right day, shown clearly and checked again."""
import copy
import json
from datetime import date, timedelta
from decimal import Decimal

import pytest
import requests

from walletslip import statement
from walletslip.assets import CURRENCIES, DUST, TODAY_ONLY
from walletslip.fx import CentralBank, nairobi_day
from walletslip.prices import PriceServiceBusy, PriceUnavailable
from walletslip.statement import StatementError
from walletslip.store import Store

from .conftest import NOW, TODAY, FakeBank, fresh_prices, reply, sign, ts
from .conftest import fast_reader as new_reader

TUESDAY = ts('2026-11-10T09:30:00')


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    real = statement.period
    monkeypatch.setattr(statement, 'period', lambda first, last, today=None: real(first, last, TODAY))


def central_bank(session, now=NOW, sleep=lambda s: None, store=None):
    return CentralBank(store or Store(), session, sleep, lambda: now)


# ------------------------------------------------------------------------------------- choosing the rate
def test_only_the_central_banks_own_rates_are_requested(bank):
    rate = central_bank(bank).rate_on(TUESDAY)
    assert (rate.rate, rate.day) == (Decimal('129.5000'), '2026-11-10')
    [(url, params)] = bank.calls
    assert url == 'https://api.frankfurter.dev/v2/rates'
    assert (params['base'], params['quotes'], params['providers']) == ('USD', 'KES', 'CBK')


@pytest.mark.parametrize('when, day', [('2026-11-10T20:59:59', '2026-11-10'), ('2026-11-10T21:00:00', '2026-11-11'),
                                       ('2026-10-31T21:00:00', '2026-11-01'), ('2025-12-31T21:00:00', '2026-01-01')])
def test_the_day_is_the_day_in_nairobi(bank, when, day):
    assert nairobi_day(ts(when)).isoformat() == day
    bank.rates = {'2026-11-10': '100', '2026-11-11': '200'}
    if day in bank.rates:
        assert central_bank(bank).rate_on(ts(when)).rate == Decimal(bank.rates[day])


@pytest.mark.parametrize('when', ['2026-11-07T10:00:00', '2026-11-08T10:00:00', '2026-11-08T20:59:59'])
def test_weekends_use_the_rate_before_and_never_the_one_after(bank, when):
    bank.rates = {'2026-11-06': '120', '2026-11-09': '140'}
    rate = central_bank(bank).rate_on(ts(when))
    assert (rate.rate, rate.day) == (Decimal(120), '2026-11-06')


def test_a_big_move_on_the_day_is_not_missed(bank):
    """These are real rates. The shilling moved 4.8% in one day."""
    bank.rates = {'2024-02-15': '153.2039', '2024-02-16': '145.8551', '2024-02-19': '142.9185'}
    found = [central_bank(bank).rate_on(ts(f'2024-02-{day}T09:00:00')).rate for day in (15, 16, 17, 19)]
    assert found == [Decimal(x) for x in ('153.2039', '145.8551', '145.8551', '142.9185')]


def test_a_rate_that_could_still_arrive_is_not_replaced_by_an_older_one(bank):
    """If we used Monday's rate today, a check made after Tuesday's rate came out would give a different answer."""
    today = ts('2026-12-01T12:00:00')
    bank.missing = {'2026-12-01'}
    with pytest.raises(PriceUnavailable, match='not ready yet'):
        central_bank(bank, today).rate_on(today)
    sunday = ts('2026-11-29T10:00:00')
    with pytest.raises(PriceUnavailable, match='not ready yet'):
        central_bank(bank, sunday).rate_on(sunday)
    assert central_bank(bank, today).rate_on(sunday).day == '2026-11-27'     # Monday's rate is out now


@pytest.mark.parametrize('last, ok', [('2026-11-03', True), ('2026-11-02', False)])
def test_a_rate_can_be_up_to_seven_days_old(bank, last, ok):
    bank.rates = {last: '120', '2026-11-12': '140'}
    if ok:
        assert central_bank(bank).rate_on(TUESDAY).day == last
    else:
        with pytest.raises(PriceUnavailable, match='within 7 days'):
            central_bank(bank).rate_on(TUESDAY)


@pytest.mark.parametrize('when, day', [('2026-11-01T10:00:00', '2026-10-30'), ('2026-10-31T10:00:00', '2026-10-30'),
                                       ('2026-01-01T10:00:00', '2026-01-01'), ('2025-12-31T10:00:00', '2025-12-31')])
def test_months_and_years_join_up(bank, when, day):
    assert central_bank(bank).rate_on(ts(when)).day == day


def test_a_holiday_at_the_end_of_a_month_is_found(bank):
    bank.missing = {'2025-12-30', '2025-12-31', '2026-01-01', '2026-01-02'}
    rates = central_bank(bank)
    assert rates.rate_on(ts('2025-12-31T10:00:00')).day == '2025-12-29'
    assert rates.rate_on(ts('2026-01-02T10:00:00')).day == '2025-12-29'


def test_a_month_is_fetched_once_and_never_into_the_future(bank):
    rates = central_bank(bank)
    for day in (2, 10, 30):
        rates.rate_on(ts(f'2026-11-{day:02}T09:00:00'))
    assert len(bank.calls) == 1 and bank.calls[0][1]['to'] == '2026-12-01'


def test_saved_rates_from_one_month_are_never_used_for_another(bank):
    rates = central_bank(bank)
    assert rates.rate_on(TUESDAY).day == '2026-11-10'
    assert rates.rate_on(ts('2026-06-10T09:00:00')).day == '2026-06-10' and len(bank.calls) == 2


def test_recent_months_are_kept_briefly_and_old_ones_for_longer(bank, monkeypatch):
    store, kept = Store(), []
    monkeypatch.setattr(store, 'put', lambda key, value, seconds: kept.append(seconds))
    rates = central_bank(bank, store=store)
    for when in ('2026-11-10T09:00:00', '2026-06-10T09:00:00'):
        rates.rate_on(ts(when))
    assert kept == [1800, 30 * 86_400]


# ------------------------------------------------------------------------------------- an unreliable service
ROW = '{"date":"2026-11-10","base":"USD","quote":"KES","rate":129.5}'


@pytest.mark.parametrize('body', [
    'not json', '5', 'null', '{"rates":1}', '[5]', '[{}]', f'[{ROW},{ROW}]',
    f'[{ROW.replace("USD", "EUR")}]', f'[{ROW.replace("KES", "UGX")}]', f'[{ROW.replace("129.5", "0.0077")}]',
    f'[{ROW.replace("129.5", "-129.5")}]', f'[{ROW.replace("129.5", "NaN")}]', f'[{ROW.replace("129.5", "129500")}]',
    f'[{ROW.replace("129.5", chr(34) + "129.5" + chr(34))}]', f'[{ROW.replace("129.5", "null")}]',
    f'[{ROW.replace("2026-11-10", "2019-01-01")}]', f'[{ROW.replace("2026-11-10", "10/11/2026")}]',
    f'[{ROW},{ROW.replace("129.5", "1e99").replace("11-10", "11-11")}]'])
def test_a_strange_answer_is_never_used_even_partly(bank, body):
    bank.replies = [reply(body)]
    with pytest.raises(PriceUnavailable, match='could not read'):
        central_bank(bank).rate_on(TUESDAY)


def test_the_extra_rate_from_just_before_the_first_day_is_accepted(bank):
    """Found with real data: if the first day has no rate, Frankfurter also sends the last one before it."""
    early = ROW.replace('2026-11-10', '2026-10-23')                          # the request starts on Saturday 24 October
    bank.replies = [reply(f'[{early},{ROW}]')]
    assert central_bank(bank).rate_on(TUESDAY).day == '2026-11-10'
    assert bank.calls[0][1]['from'] == '2026-10-24'


def test_an_empty_answer_means_there_is_no_rate(bank):
    bank.replies = [reply('[]')]
    with pytest.raises(PriceUnavailable):
        central_bank(bank).rate_on(TUESDAY)
    with pytest.raises(PriceUnavailable, match='no recent'):
        bank.replies = [reply('[]')]
        central_bank(bank).latest()


def test_busy_answers_are_tried_again_and_calls_are_spaced_out(bank):
    """Found with real data: Frankfurter refuses requests (429) that come too fast."""
    waits = []
    bank.replies = [reply('{}', 429, **{'Retry-After': '9'}), reply('{}', 503)]
    assert central_bank(bank, sleep=waits.append).rate_on(TUESDAY).rate > 0
    assert 9 in waits and waits.count(1) >= 2
    bank.replies = [reply('{}', 429)] * 4
    with pytest.raises(PriceServiceBusy, match='exchange rate service is busy'):
        central_bank(bank).rate_on(TUESDAY)


def test_network_errors_do_not_show_details(bank):
    bank.replies = [requests.ConnectionError('private detail')] * 4
    with pytest.raises(PriceServiceBusy) as error:
        central_bank(bank).rate_on(TUESDAY)
    assert 'private detail' not in str(error.value)
    bank.replies = [reply('{}', 404)]
    with pytest.raises(PriceUnavailable, match='no Central Bank of Kenya rate'):
        central_bank(bank).rate_on(TUESDAY)


# ------------------------------------------------------------------------------------- valuing payments
def test_a_kes_price_is_the_dollar_price_times_the_rate(prices, gecko):
    point = prices.price_at('solana', 'kes', TUESDAY)
    assert (point.usd_price, point.rate, point.rate_day) == (Decimal('150.123456789'), Decimal('129.5'), '2026-11-10')
    assert point.price == Decimal('150.123456789') * Decimal('129.5')
    assert all(params['vs_currency'] == 'usd' for _, params, _ in gecko.calls)


def test_other_currencies_do_not_use_the_bank(prices, bank):
    point = prices.price_at('solana', 'usd', TUESDAY)
    assert (point.usd_price, point.rate, point.rate_day) == (None, None, None)
    prices.current(['solana'], 'ngn')
    assert bank.calls == []


def test_todays_kes_comparison_uses_the_newest_rate(prices, bank):
    bank.rates = {'2026-11-27': '120', '2026-11-30': '130'}
    assert prices.current(['usd-coin'], 'kes') == {'usd-coin': Decimal('0.9998') * 130}
    assert prices.current([], 'kes') == {}


@pytest.mark.parametrize('last, ok', [('2026-12-13', True), ('2026-12-12', False)])
def test_todays_kes_comparison_never_uses_an_old_rate(bank, last, ok):
    bank.rates = {'2026-12-02': '120', last: '130'}
    rates = central_bank(bank, ts('2026-12-20T09:00:00'))
    if ok:
        assert rates.latest().day == last
    else:
        with pytest.raises(PriceUnavailable, match='no recent'):
            rates.latest()


def test_every_currency_has_a_spam_limit_worth_about_ten_us_cents():
    assert set(DUST) == set(CURRENCIES) and 'kes' in CURRENCIES and 'kes' not in TODAY_ONLY
    assert DUST['kes'] / Decimal('129.5') == pytest.approx(Decimal('0.10'), rel=Decimal('0.1'))


# ------------------------------------------------------------------------------------- statements and checks
def make(reader, prices, rpc, owner, payments):
    wallet = str(owner.pubkey())
    ids = [f'{rpc.pay(wallet, symbol, atomic, when)}:{symbol}' for symbol, atomic, when in payments]
    made = statement.build(reader, prices, wallet=wallet, first='2026-11-01', last='2026-11-30', currency='kes',
                           selected=[{'id': i} for i in ids])
    return json.loads(json.dumps({'payload': made['payload'], 'signature': sign(owner, made['message'])}))


@pytest.fixture
def signed(reader, prices, rpc, owner):
    return make(reader, prices, rpc, owner, [('USDC', 1_000_000_000, TUESDAY),
                                            ('SOL', 2_000_000_000, ts('2026-11-14T10:00:00'))])


def check(rpc, gecko, bank, document):
    report = statement.verify(new_reader(rpc, Store()), fresh_prices(gecko, bank), document)
    return report['overall'], next(c for c in report['checks'] if c['name'] == 'Values')


def test_a_kes_statement_shows_its_working_and_passes_on_another_computer(signed, rpc, gecko, bank):
    payload = signed['payload']
    usdc, sol = payload['payments']
    assert (usdc['usd_price'], usdc['rate'], usdc['rate_day']) == ('0.9998', '129.5', '2026-11-10')
    assert (usdc['price'], usdc['value']) == ('129.4741', '129474.10')       # 1,000 x 0.9998 x 129.5
    assert (sol['rate_day'], sol['value']) == ('2026-11-13', '38881.98')     # Saturday. 2 x 150.123456789 x 129.5
    assert payload['price_source'] == 'CoinGecko and the Central Bank of Kenya'
    assert payload['totals']['value'] == '168356.08'
    overall, values = check(rpc, gecko, bank, signed)
    assert overall == 'verified' and 'Central Bank of Kenya' in values['detail']


def recalculate(payload):
    for row in payload['payments']:
        row['price'] = statement.plain(Decimal(row['usd_price']) * Decimal(row['rate']))
        row['value'] = str(statement.money(Decimal(row['amount']) * Decimal(row['price'])))
    payload['totals'] = statement.totals(payload['payments'])


LIES = {
    'a better rate': lambda r: r.update(rate='140'),
    'a better dollar price': lambda r: r.update(usd_price='1.05'),
    'two changes that cancel out': lambda r: r.update(rate='139.86', usd_price='0.92574'),
    # The other number and the KES price are both less than 1% off, so only one check can catch each of these.
    'only the dollar price is more than 1% off': lambda r: r.update(usd_price='1.0118', rate='128.34'),
    'only the rate is more than 1% off': lambda r: r.update(usd_price='0.991', rate='131.06'),
    'the date of another day': lambda r: r.update(rate_day='2026-11-09'),
    'the rate and date of another day': lambda r: r.update(rate='131', rate_day='2026-11-12'),
}


@pytest.mark.parametrize('name', LIES)
def test_a_false_rate_is_caught_even_when_the_owner_signs_it(signed, rpc, gecko, bank, owner, name):
    document = copy.deepcopy(signed)
    LIES[name](document['payload']['payments'][0])
    recalculate(document['payload'])
    document['signature'] = sign(owner, statement.message(document['payload']))
    overall, values = check(rpc, gecko, bank, document)
    assert overall == 'problem' and values['status'] == 'fail'


def test_the_price_must_equal_the_dollar_price_times_the_rate(signed, rpc, gecko, bank, owner):
    row = signed['payload']['payments'][0]
    row['price'] = '129.9'                                                   # less than 1% too high
    row['value'] = str(statement.money(Decimal(row['amount']) * Decimal(row['price'])))
    signed['payload']['totals'] = statement.totals(signed['payload']['payments'])
    signed['signature'] = sign(owner, statement.message(signed['payload']))
    assert check(rpc, gecko, bank, signed)[0] == 'problem'


def test_the_wrong_days_rate_is_caught_even_if_it_is_almost_the_same(signed, rpc, gecko, owner):
    """The date must match exactly. A similar rate is not enough."""
    bank = FakeBank()
    bank.rates = {(date(2026, 10, 1) + timedelta(n)).isoformat(): f'129.{500 + n}' for n in range(60)}
    good = fresh_prices(gecko, bank).price_at('usd-coin', 'kes', TUESDAY)
    row = signed['payload']['payments'][0]
    row.update(rate=statement.plain(good.rate + Decimal('0.001')), rate_day='2026-11-11')
    recalculate(signed['payload'])
    signed['signature'] = sign(owner, statement.message(signed['payload']))
    assert check(rpc, gecko, bank, signed)[1]['status'] == 'fail'


def test_small_corrections_to_old_rates_are_accepted(signed, rpc, gecko, bank):
    for rate, overall in (('130.7', 'verified'), ('128.3', 'verified'), ('131', 'problem'), ('128', 'problem')):
        bank.default = rate
        assert check(rpc, gecko, bank, signed)[0] == overall, rate


def test_a_rate_we_cannot_look_up_is_never_verified(signed, rpc, gecko, bank):
    bank.replies = [reply('{}', 503)] * 99
    overall, values = check(rpc, gecko, bank, signed)
    assert overall == 'incomplete' and values['status'] == 'unknown'


@pytest.mark.parametrize('change', [
    lambda p: p['payments'][0].pop('rate'), lambda p: p['payments'][0].update(rate=129.5),
    lambda p: p['payments'][0].update(rate='-1'), lambda p: p['payments'][0].update(usd_price=None),
    lambda p: p['payments'][0].update(rate_day='10/11/2026'), lambda p: p['payments'][0].update(rate_day='20261110'),
    lambda p: p['payments'][0].update(rate_day=None), lambda p: p.update(price_source='CoinGecko'),
    lambda p: p.update(currency='usd'), lambda p: p.update(currency='usd', price_source='CoinGecko'),
    lambda p: p.update(currency=['kes'])])
def test_damaged_kes_files_are_refused(signed, reader, prices, change):
    change(signed['payload'])
    with pytest.raises(StatementError):
        statement.verify(reader, prices, signed)


def test_other_currencies_cannot_have_kes_details(reader, prices, rpc, owner):
    wallet = str(owner.pubkey())
    made = statement.build(reader, prices, wallet=wallet, first='2026-11-01', last='2026-11-30', currency='usd',
                           selected=[{'id': rpc.pay(wallet, 'USDC', 5_000_000, TUESDAY) + ':USDC'}])
    assert 'rate' not in made['payload']['payments'][0] and made['payload']['price_source'] == 'CoinGecko'
    made['payload']['payments'][0].update(rate='1', usd_price='1', rate_day='2026-11-10')
    with pytest.raises(StatementError):
        statement.verify(reader, prices, {'payload': made['payload']})


# ------------------------------------------------------------------------------------- the website
def scan(client, wallet):
    response = client.post('/api/scan', json={'wallet': wallet, 'first': '2026-11-01', 'last': '2026-12-01',
                                              'currency': 'kes'})
    return json.loads(response.text.splitlines()[-1])['result']


def test_the_review_shows_the_rate_and_compares_a_stablecoin_with_the_dollar(client, rpc, gecko, owner):
    wallet = str(owner.pubkey())
    rpc.pay(wallet, 'USDC', 1_000_000_000, ts('2026-11-10T09:00:00'))
    gecko.special = {('usd-coin', ts('2026-11-10T09:00:00')): '0.9008'}
    result = scan(client, wallet)
    [row] = result['payments']
    assert (row['usd_price'], row['rate'], row['rate_day']) == ('0.9008', '129.5', '2026-11-10')
    assert row['value'] == '116653.60' and row['suggested']
    assert row['note'] == 'USDC was worth 0.9008 USD then, not 1.'
    assert result['today']['USDC'] == '129.4741'


def test_spam_worth_a_few_shillings_is_not_selected(client, rpc, owner):
    wallet = str(owner.pubkey())
    for n, atomic in enumerate((10_000, 90_000, 110_000)):                   # about 1, 12 and 14 shillings
        rpc.pay(wallet, 'USDC', atomic, TUESDAY + n)
    assert [row['suggested'] for row in scan(client, wallet)['payments']] == [False, False, True]


def test_a_payment_without_a_rate_yet_is_explained_and_not_selected(client, rpc, bank, owner):
    wallet = str(owner.pubkey())
    bank.missing = {'2026-12-01'}
    rpc.pay(wallet, 'USDC', 5_000_000, ts('2026-12-01T09:00:00'))
    [row] = scan(client, wallet)['payments']
    assert (row['value'], row['rate'], row['suggested']) == (None, None, False)
    assert 'not ready yet' in row['price_problem']
