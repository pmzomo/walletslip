"""Receipts: what moved for each owner, what it was worth then and now, and the fee. Nothing is stored."""
from decimal import Decimal as D
from pathlib import Path

import pytest

from walletslip.assets import BY_SYMBOL
from walletslip.receipt import NOT_FOUND, ReceiptError, build, money_text, movements, signature_from

from .conftest import HOUR, NOW, address

USDC = BY_SYMBOL['USDC'].mint
WSOL = 'So11111111111111111111111111111111111111112'
RENT = 2_039_280


def tx(keys, before, after, rows=(), fee=5000, err=None, signers=1):
    """keys[0] pays the fee. rows: (account index, mint, owner, before, after)."""
    pre = [{'accountIndex': i, 'mint': m, 'owner': o, 'uiTokenAmount': {'amount': str(b), 'decimals': 6}}
           for i, m, o, b, _ in rows if b is not None]
    post = [{'accountIndex': i, 'mint': m, 'owner': o, 'uiTokenAmount': {'amount': str(a), 'decimals': 6}}
            for i, m, o, _, a in rows if a is not None]
    return {'slot': 9, 'blockTime': NOW - HOUR, 'transaction': {'signatures': ['s'], 'message': {'accountKeys': [
        {'pubkey': k, 'signer': i < signers} for i, k in enumerate(keys)]}},
        'meta': {'err': err, 'fee': fee, 'preBalances': before, 'postBalances': after, 'preTokenBalances': pre,
                 'postTokenBalances': post}}


# ------------------------------------------------------------------------------------- finding the transaction
def test_a_transaction_can_be_named_by_its_id_or_an_explorer_link(rpc):
    signature = rpc.pay(address(), 'USDC', 10, NOW - HOUR)
    for text in (signature, f'https://solscan.io/tx/{signature}', f'https://explorer.solana.com/tx/{signature}?x=1',
                 f'  {signature}\n'):
        assert signature_from(text) == signature
    for text in ('hello', 'https://solscan.io/account/' + address(), None, 'x' * 500):
        with pytest.raises(ReceiptError, match='not a Solana transaction'):
            signature_from(text)


# ------------------------------------------------------------------------------------- what moved
def test_a_token_payment_with_a_new_account_shows_the_deposit_as_a_note():
    sender, recipient, sender_usdc, recipient_usdc = address(), address(), address(), address()
    moved = movements(tx([sender, sender_usdc, recipient_usdc, recipient],
                         [10 ** 9, RENT, 0, 5 * 10 ** 9], [10 ** 9 - RENT - 5000, RENT, RENT, 5 * 10 ** 9],
                         rows=[(1, USDC, sender, 30_000_000, 5_000_000), (2, USDC, recipient, None, 25_000_000)]))
    assert moved.changes == {sender: {USDC: -25_000_000}, recipient: {USDC: 25_000_000}}
    assert moved.deposits == [{'owner': recipient, 'lamports': RENT, 'paid_by': [sender]}]
    assert (moved.fee, moved.payer) == (5000, sender)


def test_a_sol_payment_leaves_the_fee_out():
    sender, recipient = address(), address()
    moved = movements(tx([sender, recipient], [10 ** 9, 0], [10 ** 9 - 7 * 10 ** 8 - 5000, 7 * 10 ** 8]))
    assert moved.changes == {sender: {'SOL': -7 * 10 ** 8}, recipient: {'SOL': 7 * 10 ** 8}}
    assert moved.deposits == []


def test_wrapped_sol_is_sol_and_its_own_new_account_is_not_spent():
    """A swap that opens the wallet's own token account: the deposit stays with the wallet, so only 0.5 SOL moved."""
    me, my_wsol, my_token, pool_wsol, pool_token, pool = (address() for _ in range(6))
    keys = [me, my_wsol, my_token, pool_wsol, pool_token]
    before = [10 ** 10, RENT, 0, RENT + 9 * 10 ** 9, RENT]
    after = [10 ** 10 - 5 * 10 ** 8 - RENT - 5000, RENT, RENT, RENT + 95 * 10 ** 8, RENT]
    rows = [(1, WSOL, me, 0, 0), (2, 'Tok', me, None, 70), (3, WSOL, pool, 9 * 10 ** 9, 95 * 10 ** 8),
            (4, 'Tok', pool, 1000, 930)]
    moved = movements(tx(keys, before, after, rows))
    assert moved.changes == {me: {'SOL': -5 * 10 ** 8, 'Tok': 70}, pool: {'SOL': 5 * 10 ** 8, 'Tok': -70}}
    assert moved.deposits == []


def test_an_incomplete_transaction_is_refused():
    with pytest.raises(ReceiptError, match='incomplete'):
        movements(tx([address(), address()], [1], [1, 2]))
    broken = tx([address(), address()], [1, 1], [1, 1], rows=[(1, USDC, None, 1, 2)])
    with pytest.raises(ReceiptError, match='incomplete'):
        movements(broken)


# ------------------------------------------------------------------------------------- the receipt
def test_a_received_payment_from_the_wallets_side(rpc, reader, prices):
    wallet, sender = address(), address()
    signature = rpc.pay(wallet, 'USDC', 25_000_000, NOW - HOUR, sender=sender)
    receipt = build(reader, prices, signature, wallet=wallet)
    assert (receipt['kind'], receipt['wallet'], receipt['chosen'], receipt['ok']) == ('received', wallet, True, True)
    assert receipt['story'] == {'asset': USDC, 'from': [sender], 'to': [wallet]}
    [line] = receipt['lines']
    assert line['amount'] == '25' and line['then']['value'] == '25.00' and line['then']['price'] == '0.9998'
    assert line['now'] == {'price': '0.9998', 'value': '25.00', 'change': '0.00'}  # 24.995, rounded half up
    assert receipt['assets'][USDC] == {'symbol': 'USDC', 'name': 'USD Coin', 'listed': True, 'mint': USDC}
    assert receipt['fee']['payer'] == sender and receipt['fee']['amount'] == '0.000005'
    assert receipt['source'] == 'CoinGecko'


def test_without_a_wallet_it_is_from_the_side_of_whoever_paid_the_fee(rpc, reader, prices):
    wallet, sender = address(), address()
    receipt = build(reader, prices, rpc.pay(wallet, 'SOL', 10 ** 9, NOW - HOUR, sender=sender))
    assert (receipt['kind'], receipt['wallet'], receipt['chosen']) == ('sent', sender, False)
    assert receipt['story'] == {'asset': 'SOL', 'from': [sender], 'to': [wallet]}
    assert receipt['lines'][0]['then']['value'] == '-150.12'                   # 1 SOL at 150.123456789


def test_kes_uses_the_central_bank_rate_for_that_day(rpc, reader, prices):
    wallet = address()
    receipt = build(reader, prices, rpc.pay(wallet, 'USDC', 10 ** 6, NOW - 30 * HOUR), wallet=wallet, currency='kes')
    then = receipt['lines'][0]['then']
    assert then['rate'] == '129.5' and then['usd_price'] == '0.9998' and then['value'] == '129.47'
    assert receipt['source'] == 'CoinGecko and the Central Bank of Kenya'


def test_a_token_coingecko_lists_is_named_and_priced_by_its_exact_address(rpc, reader, prices, gecko):
    wallet, mint = address(), address()
    gecko.contracts[mint] = {'id': 'some-coin', 'symbol': 'some', 'name': 'Some <b>Coin</b>'}
    gecko.base['some-coin'] = '2'
    receipt = build(reader, prices, rpc.pay_token(wallet, mint, 3_000_000, NOW - HOUR), wallet=wallet)
    assert receipt['assets'][mint] == {'symbol': 'SOME', 'name': 'Some bCoin/b', 'listed': True, 'mint': mint}
    assert receipt['lines'][0]['then']['value'] == '6.00'


def test_a_token_coingecko_does_not_list_has_no_name_and_no_price(rpc, reader, prices):
    wallet, mint = address(), address()
    receipt = build(reader, prices, rpc.pay_token(wallet, mint, 3_000_000, NOW - HOUR), wallet=wallet)
    assert receipt['assets'][mint]['listed'] is False and receipt['assets'][mint]['symbol'] == ''
    assert receipt['lines'][0]['then'] is None and 'does not list' in receipt['lines'][0]['problem']


def test_a_failed_transaction_and_a_wallet_with_no_changes(rpc, reader, prices):
    wallet = address()
    failed = rpc.add(NOW - HOUR, sol={wallet: 5}, err={'InstructionError': [0, 'x']})
    assert build(reader, prices, failed)['kind'] == 'failed' and build(reader, prices, failed)['ok'] is False
    paid = rpc.pay(address(), 'USDC', 5, NOW - HOUR)
    assert build(reader, prices, paid, wallet=wallet)['kind'] == 'none'


def test_a_transaction_that_is_not_on_mainnet_or_a_bad_request(rpc, reader, prices):
    missing = signature_from(rpc.pay(address(), 'USDC', 5, NOW - HOUR))
    rpc.txs.pop(missing)
    with pytest.raises(ReceiptError, match='could not find'):
        build(reader, prices, missing)
    assert 'devnet' in NOT_FOUND
    with pytest.raises(ReceiptError, match='currency'):
        build(reader, prices, missing, currency='ugx')
    with pytest.raises(Exception, match='not a valid'):
        build(reader, prices, missing, wallet='nope')


def test_money_text():
    assert [money_text(D(x)) for x in ('12.345', '-0.004567', '0', '0.5', '-1.005')] == \
        ['12.35', '-0.004567', '0.00', '0.50', '-1.01']


# ------------------------------------------------------------------------------------- the website
def test_the_receipt_api_and_pages(client, rpc):
    wallet = address()
    signature = rpc.pay(wallet, 'USDC', 25_000_000, NOW - HOUR)
    answer = client.get(f'/api/receipt/{signature}', params={'wallet': wallet, 'currency': 'eur'})
    assert answer.status_code == 200 and answer.json()['kind'] == 'received' and answer.json()['currency'] == 'eur'
    assert answer.headers['cache-control'] == 'no-store'
    assert client.get('/api/receipt/hello').json()['error'].startswith('That is not a Solana transaction')
    for path in ('/receipt', f'/receipt/{signature}'):
        page = client.get(path)
        assert page.status_code == 200 and 'receipt.js' in page.text
    assert client.get('/api/receipt/' + 'x' * 101).status_code == 422


def test_the_receipt_page_asks_with_the_wallet_in_the_body_so_it_stays_out_of_server_logs(client, rpc):
    """Found in a review: the page asked for /api/receipt/<tx>?wallet=..., and web servers log addresses, so every
    receipt opened left its wallet address in the server's logs."""
    wallet = address()
    signature = rpc.pay(wallet, 'USDC', 25_000_000, NOW - HOUR)
    answer = client.post('/api/receipt', json={'signature': signature, 'wallet': wallet, 'currency': 'eur'})
    assert answer.status_code == 200 and answer.json()['kind'] == 'received' and answer.json()['currency'] == 'eur'
    assert answer.headers['cache-control'] == 'no-store'
    assert client.post('/api/receipt', json={'signature': 'hello'}).json()['error'].startswith('That is not a Solana')
    assert client.post('/api/receipt', json={'signature': 'x' * 101}).status_code == 422
    page = (Path(__file__).parent.parent / 'src' / 'walletslip' / 'static' / 'receipt.js').read_text(encoding='utf-8')
    assert "postJson('/api/receipt', { signature, wallet, currency }" in page and '?wallet' not in page


def test_receipts_are_limited_for_each_visitor(reader, prices, rpc):
    from fastapi.testclient import TestClient

    from walletslip.web import Settings, create_app
    limited = TestClient(create_app(Settings(cache=':memory:', requests_per_minute=2), reader, prices))
    signature = rpc.pay(address(), 'USDC', 5, NOW - HOUR)
    codes = [limited.get(f'/api/receipt/{signature}').status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    assert limited.get('/receipt').status_code == 200  # pages are never limited
