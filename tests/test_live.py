"""Real data, read only: run with WALLETSLIP_LIVE=1. With no API key this is slow, because CoinGecko limits free use."""
import os
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from chainkit import parse
from solders.keypair import Keypair

from walletslip import statement
from walletslip.assets import ASSETS, BY_SYMBOL, CURRENCIES, SOL, TODAY_ONLY
from walletslip.fx import CentralBank, Valuer
from walletslip.prices import PriceServiceBusy
from walletslip.solana import PAYMENT, Reader, _account
from walletslip.store import Store
from walletslip.web import CoinGecko, Settings, load_env_file

from .conftest import sign

pytestmark = [pytest.mark.live, pytest.mark.skipif(os.environ.get('WALLETSLIP_LIVE') != '1',
                                                   reason='set WALLETSLIP_LIVE=1 to use the network')]


@pytest.fixture(scope='module')
def real():
    load_env_file()
    settings, store = Settings.from_env(), Store()
    return (Reader(settings.rpc_urls, store),
            Valuer(CoinGecko(store, settings.coingecko_key, settings.coingecko_plan), CentralBank(store)))


def patient(func):
    for _ in range(4):
        try:
            return func()
        except PriceServiceBusy:
            time.sleep(60)
    return func()


def test_every_token_is_right_on_solana(real):
    reader, _ = real
    reader.check_network()
    for asset in ASSETS:
        if asset is SOL:
            continue
        info = reader.rpc.account_info(asset.mint)
        assert info['owner'] == asset.program, asset.symbol
        assert info['data']['parsed']['type'] == 'mint'
        assert info['data']['parsed']['info']['decimals'] == asset.decimals, asset.symbol


def test_every_token_is_right_on_coingecko(real):
    _, prices = real
    for asset in ASSETS:
        if asset is SOL:
            continue
        body = patient(lambda a=asset: prices.gecko._get(f'/coins/{a.coin_id}', {
            'localization': 'false', 'tickers': 'false', 'market_data': 'false', 'community_data': 'false',
            'developer_data': 'false'}))
        detail = body['detail_platforms']['solana']
        assert (detail['contract_address'], int(detail['decimal_place'])) == (asset.mint, asset.decimals), asset.symbol


def test_every_currency_is_supported(real):
    _, prices = real
    assert set(CURRENCIES) - {'kes'} <= set(patient(lambda: prices.gecko._get('/simple/supported_vs_currencies', {})))
    for code in TODAY_ONLY:
        assert patient(lambda c=code: prices.usd_rate_today(c)) > 0


def test_past_kes_rates_match_the_central_bank_of_kenya(real):
    """These come from the bank's own file, except the last two, which come from news reports quoting its rates."""
    _, prices = real
    for day, rate in (('2021-02-18', '109.5471'), ('2023-03-10', '128.8882'), ('2024-01-03', '157.3235'),
                      ('2026-11-05', '129.96'), ('2026-11-26', '130.06')):
        when = int(datetime.fromisoformat(f'{day}T09:00:00+00:00').timestamp())
        found = patient(lambda w=when: prices.bank.rate_on(w))
        assert (found.day, found.rate) == (day, Decimal(rate))
    saturday = int(datetime(2024, 2, 17, 9, tzinfo=UTC).timestamp())
    assert patient(lambda: prices.bank.rate_on(saturday)).day == '2024-02-16'
    point = patient(lambda: prices.price_at('usd-coin', 'kes', int(time.time()) - 30 * 86400))
    assert point.price == point.usd_price * point.rate and 100 < point.price < 200


@pytest.mark.parametrize('days', [1, 20, 200, 360])
def test_prices_are_close_to_the_payment_time(real, days):
    _, prices = real
    point = patient(lambda: prices.price_at('solana', 'usd', int(time.time()) - days * 86400))
    assert point.price > 0 and point.gap <= 45 * 60


def test_a_real_version_1_payment_becomes_a_statement_that_can_be_checked(real):
    """Find a wallet that has just received USDC in a version 1 transaction, then make and check its statement."""
    reader, prices = real
    usdc, today = BY_SYMBOL['USDC'], datetime.now(UTC).date()
    for item in reader.rpc.signatures_for_address(usdc.mint, limit=60):
        tx = reader.transaction(item['signature']) if item['err'] is None else None
        if not tx or tx['version'] != 1 or not tx['blockTime']:
            continue
        owners = {row['owner'] for row in tx['meta']['postTokenBalances'] if row['mint'] == usdc.mint and row['owner']}
        for wallet in owners:
            if parse.owner_delta(tx, wallet, usdc.mint) < 10_000:
                continue
            payment = reader.payment(wallet, item['signature'], 'USDC')
            if payment is None or payment.kind != PAYMENT:
                continue
            assert payment.atomic == parse.owner_delta(tx, wallet, usdc.mint)
            result = patient(lambda p=payment, w=wallet: statement.build(
                reader, prices, wallet=w, first=(today - timedelta(days=1)).isoformat(), last=today.isoformat(),
                currency='usd', selected=[{'id': p.id}]))
            stranger = Keypair()  # not the wallet's owner, so the approval must fail while everything else passes
            report = patient(lambda r=result, s=stranger: statement.verify(
                Reader(reader.rpc.urls, Store()), prices, {'payload': r['payload'],
                                                           'signature': sign(s, r['message'])}))
            states = {c['name']: c['status'] for c in report['checks']}
            assert states.pop('Wallet approval') == 'fail' and set(states.values()) == {'pass'}, report['checks']
            return
    pytest.skip('no plain version 1 USDC payment in this sample')


def test_a_whole_scan_of_a_quiet_wallet(real):
    """Like a person's own wallet. Bots and exchanges have far too much activity for a statement."""
    reader, _ = real
    usdc, end, tried = BY_SYMBOL['USDC'], int(time.time()) + 60, set()
    for item in reader._call(lambda: reader.rpc.signatures_for_address(usdc.mint, limit=150)):
        tx = reader.transaction(item['signature']) if item['err'] is None else None
        for row in (tx or {}).get('meta', {}).get('postTokenBalances') or []:
            wallet = row['owner']
            if row['mint'] != usdc.mint or not wallet or wallet in tried \
                    or parse.owner_delta(tx, wallet, usdc.mint) <= 0:
                continue
            tried.add(wallet)
            listed = [reader._call(lambda a=a: reader.rpc.signatures_for_address(a, limit=40))
                      for a in (wallet, _account(wallet, usdc))]
            if len(tried) > 25:
                pytest.skip('no quiet wallet in this sample')
            if any(len(rows) == 40 for rows in listed):
                continue
            found = reader.scan(wallet, end - 30 * 86400, end)
            assert any(p.signature == item['signature'] and p.symbol == 'USDC' for p in found)
            return
    pytest.skip('no quiet wallet in this sample')
