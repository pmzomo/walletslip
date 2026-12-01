"""Statements: exact totals, and a check that cannot be fooled or call something verified when it was not checked."""
import copy
import json
import subprocess
import sys
from decimal import Decimal

import pytest
from chainkit.rpc import RpcError
from solders.keypair import Keypair

from walletslip import statement
from walletslip.assets import BY_SYMBOL
from walletslip.prices import CoinGecko
from walletslip.solana import SolanaError
from walletslip.statement import StatementError
from walletslip.store import Store

from .conftest import NOW, TODAY, address, fast_reader, sign, ts

DAY = ts('2026-11-10T09:30:00')


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    real = statement.period
    monkeypatch.setattr(statement, 'period', lambda first, last, today=None: real(first, last, TODAY))


def make(reader, prices, wallet, ids, **changes):
    args = {'wallet': wallet, 'first': '2026-11-01', 'last': '2026-11-30', 'currency': 'usd', 'name': 'Amina W.',
            'selected': [{'id': i, 'label': 'Design work'} for i in ids]}
    return statement.build(reader, prices, **{**args, **changes})


@pytest.fixture
def signed(reader, prices, rpc, owner):
    wallet = str(owner.pubkey())
    ids = [rpc.pay(wallet, 'USDC', 1_500_000_000, DAY) + ':USDC', rpc.pay(wallet, 'SOL', 2_500_000_000, DAY) + ':SOL']
    result = make(reader, prices, wallet, ids)
    return {'payload': result['payload'], 'signature': sign(owner, result['message'])}


def fresh(rpc, gecko):
    """Another person's computer, with nothing cached."""
    store = Store()
    return (fast_reader(rpc, store),
            CoinGecko(store, session=gecko, sleep=lambda s: None, clock=lambda: NOW))


def status(report, name):
    return next(c['status'] for c in report['checks'] if c['name'] == name)


# ------------------------------------------------------------------------------------- building
def test_values_totals_and_months_are_exact(reader, prices, rpc, gecko):
    wallet = address()
    ids = [rpc.pay(wallet, 'USDC', 1_500_000_000, DAY) + ':USDC',
           rpc.pay(wallet, 'SOL', 2_500_000_000, ts('2026-10-31T23:59:59')) + ':SOL',
           rpc.pay(wallet, 'USDC', 333_333, DAY + 60) + ':USDC']
    payload = make(reader, prices, wallet, ids, first='2026-10-01')['payload']
    assert [(p['asset'], p['amount'], p['price'], p['value']) for p in payload['payments']] == [
        ('SOL', '2.5', '150.123456789', '375.31'), ('USDC', '1500', '0.9998', '1499.70'),
        ('USDC', '0.333333', '0.9998', '0.33')]
    assert payload['totals'] == {
        'count': 3, 'value': '1875.34',
        'by_asset': [{'asset': 'SOL', 'amount': '2.5', 'value': '375.31'},
                     {'asset': 'USDC', 'amount': '1500.333333', 'value': '1500.03'}],
        'by_month': [{'month': '2026-10', 'value': '375.31'}, {'month': '2026-11', 'value': '1500.03'}]}


def test_the_browser_cannot_choose_amounts_or_add_payments(reader, prices, rpc):
    wallet, other = address(), address()
    mine, theirs = rpc.pay(wallet, 'USDC', 5_000_000, DAY), rpc.pay(other, 'USDC', 9_000_000_000, DAY)
    outside = rpc.pay(wallet, 'USDC', 5_000_000, ts('2026-10-31T23:59:59'))
    selected = [{'id': f'{mine}:USDC', 'label': '', 'amount': '999999', 'value': '999999'}]
    assert make(reader, prices, wallet, [], selected=selected)['payload']['totals']['value'] == '5.00'
    made_up = str(Keypair().sign_message(b'x'))
    for bad in ([f'{theirs}:USDC'], [f'{outside}:USDC'], [f'{made_up}:USDC'], [f'{mine}:SOL'], [f'{mine}:DOGE'],
                [f'{mine}:USDC', f'{mine}:USDC'], ['nonsense'], ['']):
        with pytest.raises(StatementError):
            make(reader, prices, wallet, bad)


def test_a_missing_price_stops_the_statement(reader, prices, rpc, gecko):
    wallet = address()
    ids = [rpc.pay(wallet, 'USDC', 5, DAY) + ':USDC']
    gecko.earliest = NOW + 10
    with pytest.raises(Exception, match='plan does not include'):
        make(reader, prices, wallet, ids)


@pytest.mark.parametrize('change', [
    {'currency': 'kes'}, {'currency': 'xyz'}, {'selected': []}, {'first': '2026-12-02', 'last': '2026-12-02'},
    {'first': '2026-11-30', 'last': '2026-11-01'}, {'first': '2025-11-01'}, {'first': '2026-11-1'}, {'first': ''},
    {'first': '20261101'}, {'first': '2019-01-01', 'last': '2019-01-02'}, {'name': 'x' * 81},
    {'name': 'Amina‮evil'}, {'name': 'a\x00b'}, {'name': 5}])
def test_bad_requests_are_explained(reader, prices, rpc, change):
    wallet = address()
    ids = [rpc.pay(wallet, 'USDC', 5, DAY) + ':USDC']
    with pytest.raises(StatementError):
        make(reader, prices, wallet, ids, **change)


def test_periods_use_whole_utc_days():
    assert statement.period('2026-11-01', '2026-11-01') == (ts('2026-11-01'), ts('2026-11-02'))
    assert statement.period('2025-12-01', '2026-12-01')[0] == ts('2025-12-01')   # 366 days is the longest
    with pytest.raises(StatementError):
        statement.period('2025-11-30', '2026-12-01')


def test_rounding_and_notes_about_stablecoins():
    assert statement.money(Decimal('0.005')) == Decimal('0.01') and statement.money(Decimal('1.004')) == 1
    assert [statement.plain(Decimal(x)) for x in ('1E+3', '0.10', '0', '1E-9')] == ['1000', '0.1', '0', '0.000000001']
    note = statement.peg_note(BY_SYMBOL['USDC'], 'usd', Decimal('0.8774'))
    assert note == 'USDC was worth 0.8774 USD then, not 1.'
    for asset, currency, price in (('USDC', 'usd', '0.995'), ('USDC', 'eur', '0.9'), ('SOL', 'usd', '150')):
        assert statement.peg_note(BY_SYMBOL[asset], currency, Decimal(price)) == ''


# ------------------------------------------------------------------------------------- checking
def test_an_honest_signed_statement_is_verified_on_another_computer(signed, rpc, gecko):
    document = json.loads(json.dumps(signed))
    report = statement.verify(*fresh(rpc, gecko), document)
    assert report['overall'] == 'verified' and {c['status'] for c in report['checks']} == {'pass'}
    assert len(report['by_sender']) == 2 and report['by_sender'][0]['value'] == '1499.70'


def test_names_in_any_language_keep_the_same_fingerprint(reader, prices, rpc, gecko, owner):
    wallet = str(owner.pubkey())
    ids = [rpc.pay(wallet, 'USDC', 5_000_000, DAY) + ':USDC']
    result = make(reader, prices, wallet, ids, name='Wanjikũ محمد सीता 😀 "quotes" \\ <b>')
    document = json.loads(json.dumps({'payload': result['payload'], 'signature': sign(owner, result['message'])}))
    assert statement.verify(*fresh(rpc, gecko), document)['overall'] == 'verified'


CHANGES = {
    'amount': lambda p: p['payments'][0].update(amount='9999'),
    'value and totals': lambda p: (p['payments'][0].update(value='99999.00'),
                                   p.update(totals=statement.totals(p['payments']))),
    'price, value and totals': lambda p: (p['payments'][0].update(price='2', value=str(statement.money(
        Decimal(p['payments'][0]['amount']) * 2))), p.update(totals=statement.totals(p['payments']))),
    'total': lambda p: p['totals'].update(value='99999.00'),
    'name': lambda p: p.update(name='Someone Else'),
    'label': lambda p: p['payments'][0].update(label='Salary from a big company'),
    'sender': lambda p: p['payments'][0].update(senders=[address()]),
    'wallet': lambda p: p.update(wallet=address()),
    'time': lambda p: p['payments'][0].update(received_at='2026-11-11T09:30:00Z', price_at='2026-11-11T10:00:00Z'),
    'currency': lambda p: p.update(currency='gbp'),
    'removed payment': lambda p: (p['payments'].pop(), p.update(totals=statement.totals(p['payments']))),
    'made up payment': lambda p: (p['payments'][0].update(signature=str(Keypair().sign_message(b'y')))),
}


@pytest.mark.parametrize('name', CHANGES)
def test_any_change_after_signing_is_caught(signed, rpc, gecko, name):
    document = copy.deepcopy(signed)
    CHANGES[name](document['payload'])
    report = statement.verify(*fresh(rpc, gecko), document)
    assert report['overall'] == 'problem' and status(report, 'Wallet approval') == 'fail'


@pytest.mark.parametrize('name, failed', [
    ('amount', 'Payments on Solana'), ('value and totals', 'Values'), ('price, value and totals', 'Values'),
    ('total', 'Totals'), ('sender', 'Payments on Solana'), ('time', 'Payments on Solana'),
    ('made up payment', 'Payments on Solana')])
def test_a_lie_is_caught_even_when_the_owner_signs_it(signed, rpc, gecko, owner, name, failed):
    """The wallet's owner is the person most likely to cheat, so a valid signature must not be enough."""
    document = copy.deepcopy(signed)
    CHANGES[name](document['payload'])
    document['signature'] = sign(owner, statement.message(document['payload']))
    report = statement.verify(*fresh(rpc, gecko), document)
    assert status(report, 'Wallet approval') == 'pass' and status(report, failed) == 'fail'
    assert report['overall'] == 'problem'


def test_an_old_price_cannot_be_used(signed, rpc, gecko, owner):
    document = copy.deepcopy(signed)
    document['payload']['payments'][0]['price_at'] = '2026-11-10T05:00:00Z'
    document['signature'] = sign(owner, statement.message(document['payload']))
    assert status(statement.verify(*fresh(rpc, gecko), document), 'Values') == 'fail'


def test_listing_a_swap_as_income_is_caught(reader, prices, rpc, gecko, owner):
    wallet, pool = str(owner.pubkey()), address()
    swap = rpc.add(DAY, sol={wallet: -10 ** 9, pool: 10 ** 9},
                   tokens=[(pool, 'USDC', -150_000_000), (wallet, 'USDC', 150_000_000)], payer=wallet)
    result = make(reader, prices, wallet, [f'{swap}:USDC'])
    document = {'payload': result['payload'], 'signature': sign(owner, result['message'])}
    report = statement.verify(*fresh(rpc, gecko), document)
    assert status(report, 'Kind of payment') == 'fail' and report['overall'] == 'problem'


def test_an_unsigned_statement_is_never_verified(signed, rpc, gecko):
    report = statement.verify(*fresh(rpc, gecko), {'payload': signed['payload']})
    assert report['overall'] == 'incomplete' and status(report, 'Wallet approval') == 'unknown'


@pytest.mark.parametrize('bad', ['x', 'AAAA', '=' * 88, 'A' * 86 + '==', 'é' * 88])
def test_a_broken_signature_fails(signed, rpc, gecko, bad):
    report = statement.verify(*fresh(rpc, gecko), {**signed, 'signature': bad})
    assert status(report, 'Wallet approval') == 'fail'


def test_nothing_is_verified_when_solana_or_coingecko_cannot_be_reached(signed, rpc, gecko, monkeypatch):
    reader, prices = fresh(rpc, gecko)
    rpc.errors = [RpcError('x', transient=True)] * 99
    report = statement.verify(reader, prices, signed)
    assert report['overall'] == 'incomplete' and status(report, 'Payments on Solana') == 'unknown'
    assert status(report, 'Kind of payment') == 'unknown'
    rpc.errors, (reader, prices) = [], fresh(rpc, gecko)
    gecko.earliest = NOW + 10
    report = statement.verify(reader, prices, signed)
    assert report['overall'] == 'incomplete' and status(report, 'Values') == 'unknown'

    def offline():
        raise SolanaError('wrong network')

    gecko.earliest, (reader, prices) = 0, fresh(rpc, gecko)
    monkeypatch.setattr(reader, 'check_network', offline)
    assert statement.verify(reader, prices, signed)['overall'] == 'incomplete'


def test_a_node_that_is_slightly_behind_does_not_make_an_honest_statement_look_false(signed, rpc, gecko):
    for row in signed['payload']['payments']:
        rpc.hidden[row['signature']] = 2
    assert statement.verify(*fresh(rpc, gecko), signed)['overall'] == 'verified'


def test_a_file_full_of_made_up_payments_does_not_make_us_wait_for_each_one(signed, rpc, gecko):
    document = copy.deepcopy(signed)
    row = document['payload']['payments'][0]
    document['payload']['payments'] = [{**row, 'signature': str(Keypair().sign_message(bytes([n])))}
                                       for n in range(200)]
    reader, prices = fresh(rpc, gecko)
    assert statement.verify(reader, prices, document)['overall'] == 'problem'
    assert rpc.reads < 220


def test_small_corrections_to_old_prices_are_accepted_and_bigger_ones_are_not(signed, rpc, gecko):
    for price, expected in (('151.5', 'pass'), ('148.7', 'pass'), ('152', 'fail'), ('148', 'fail')):
        gecko.base['solana'] = price
        assert status(statement.verify(*fresh(rpc, gecko), signed), 'Values') == expected, price


BROKEN = {
    'not an object': lambda d: [],
    'no payload': lambda d: {'signature': d['signature']},
    'extra field': lambda d: {**d, 'extra': 1},
    'extra payload field': lambda d: {**d, 'payload': {**d['payload'], 'extra': 1}},
    'signature is a number': lambda d: {**d, 'signature': 5},
    'another version': lambda d: {**d, 'payload': {**d['payload'], 'version': 2}},
    'version is true': lambda d: {**d, 'payload': {**d['payload'], 'version': True}},
    'another network': lambda d: {**d, 'payload': {**d['payload'], 'network': 'solana-devnet'}},
    'no payments': lambda d: {**d, 'payload': {**d['payload'], 'payments': []}},
    'too many payments': lambda d: {**d, 'payload': {**d['payload'], 'payments': d['payload']['payments'] * 101}},
    'the same payment twice': lambda d: {**d, 'payload': {**d['payload'],
                                                          'payments': d['payload']['payments'][:1] * 2}},
    'payment outside the period': lambda d: {**d, 'payload': {**d['payload'], 'period': {'from': '2026-11-11',
                                                                                        'to': '2026-11-30'}}},
    'extra payment field': lambda d: {**d, 'payload': {**d['payload'], 'payments': [
        {**d['payload']['payments'][0], 'extra': 1}]}},
    'bad wallet': lambda d: {**d, 'payload': {**d['payload'], 'wallet': 'x'}},
    'hidden characters': lambda d: {**d, 'payload': {**d['payload'], 'name': 'a‮b'}},
    'kes': lambda d: {**d, 'payload': {**d['payload'], 'currency': 'kes'}},
}
for _field, _bad in (('amount', '-5'), ('amount', '1e9'), ('amount', 5), ('value', 'NaN'), ('price', '٣'),
                     ('price', '1' * 61), ('mint', 'x'), ('asset', 'DOGE'), ('senders', 'x'), ('senders', ['x']),
                     ('signature', 'x'), ('received_at', 'x'), ('received_at', None), ('price_at', '2026-11-10'),
                     ('label', None)):
    BROKEN[f'{_field}={_bad!r:.12}'] = (lambda field, bad: lambda d: {**d, 'payload': {
        **d['payload'], 'payments': [{**d['payload']['payments'][0], field: bad}]}})(_field, _bad)


@pytest.mark.parametrize('name', BROKEN)
def test_files_from_anyone_are_checked_before_use(signed, reader, prices, name):
    with pytest.raises(StatementError):
        statement.verify(reader, prices, BROKEN[name](copy.deepcopy(signed)))


def test_file_checks_still_run_when_python_is_optimised():
    code = ('from walletslip.statement import StatementError, parse_document\n'
            'try:\n    parse_document({"payload": {k: 1 for k in __import__("walletslip.statement", fromlist=["x"])'
            '.PAYLOAD_KEYS} | {"format": "walletslip-statement", "version": 1}})\n'
            'except StatementError:\n    print("refused", __debug__)')
    run = subprocess.run([sys.executable, '-O', '-c', code], capture_output=True, text=True, check=False)
    assert run.stdout.strip() == 'refused False', run.stderr


def test_the_wallet_message_says_what_it_does(signed):
    text = statement.message(signed['payload'])
    assert 'cannot move money' in text and signed['payload']['wallet'] in text and 'Total: 1875.01 USD' in text
    assert statement.fingerprint(signed['payload']) in text
