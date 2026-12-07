"""Signed receipts: what a payment was for, signed by the wallets on both sides, checked against Solana each time."""
import copy

import pytest
from solders.keypair import Keypair
from solders.pubkey import Pubkey
from solders.signature import Signature

from walletslip import signed, statement
from walletslip.assets import BY_SYMBOL
from walletslip.receipt import build
from walletslip.signed import SignedError, check, claim_for, message, parse
from walletslip.solana import SolanaError
from walletslip.store import Store

from .conftest import HOUR, NOW, TODAY, address, fast_reader

DAY = NOW - 20 * 86_400


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    real = statement.period
    monkeypatch.setattr(statement, 'period', lambda first, last, today=None: real(first, last, TODAY))


def sign(keypair: Keypair, text: str) -> str:
    """Like a wallet app: an Ed25519 signature of the text's UTF-8 bytes, written in base58."""
    return str(keypair.sign_message(text.encode()))


@pytest.fixture
def people():
    return Keypair(), Keypair()  # the receiver and the payer


@pytest.fixture
def paid(rpc, people):
    receiver, payer = people
    return rpc.pay(str(receiver.pubkey()), 'USDC', 250_500_000, NOW - HOUR, sender=str(payer.pubkey()))


def details(reader, paid, people, **changes):
    receiver = people[0]
    args = {'to': str(receiver.pubkey()), 'asset': 'USDC', 'invoice': 'INV-2026-014',
            'purpose': 'Website design, November'}
    return claim_for(reader, paid, **{**args, **changes})


def document(made, *, to=None, payer=None):
    """A signed receipt as its link carries it."""
    signatures = {}
    if to:
        signatures['to'] = sign(to, made['message'])
    if payer:
        signatures['from'] = sign(payer, made['message'])
    return {'claim': made['claim'], 'signatures': signatures}


def status(report, name):
    return next(c['status'] for c in report['checks'] if c['name'] == name)


# ------------------------------------------------------------------------------------- the details to sign
def test_the_details_come_from_solana_and_the_text_says_what_signing_means(reader, paid, people):
    receiver, payer = people
    made = details(reader, paid, people)
    assert made['claim'] == {'version': 1, 'tx': paid, 'from': str(payer.pubkey()), 'to': str(receiver.pubkey()),
                             'asset': 'USDC', 'amount': '250.5', 'invoice': 'INV-2026-014',
                             'purpose': 'Website design, November'}
    assert made['message'] == '\n'.join([
        'WalletSlip signed receipt', '',
        f'Transaction: {paid}',
        f'From: {payer.pubkey()}',
        f'To: {receiver.pubkey()}',
        'Amount: 250.5 USDC',
        f'Token: {BY_SYMBOL["USDC"].mint}',
        'Invoice: INV-2026-014',
        'For: Website design, November', '',
        'Signing is free and cannot move money. It shows that this wallet approved these payment details. It does '
        'not prove who owns the wallet, or that anything was delivered.'])


def test_a_sol_payment_and_no_invoice_number(reader, rpc, people):
    receiver, payer = people
    paid = rpc.pay(str(receiver.pubkey()), 'SOL', 1_500_000_000, NOW - HOUR, sender=str(payer.pubkey()))
    made = details(reader, paid, people, asset='SOL', invoice='  ')
    assert made['claim']['amount'] == '1.5' and made['claim']['invoice'] == ''
    assert 'Amount: 1.5 SOL\nToken: SOL, Solana\'s own coin\nFor: Website design' in made['message']
    assert 'Invoice' not in made['message']


def test_the_asset_can_be_named_by_its_token_address(reader, paid, people):
    assert details(reader, paid, people, asset=BY_SYMBOL['USDC'].mint)['claim']['asset'] == 'USDC'


def test_words_are_kept_on_one_line_in_one_standard_form(reader, paid, people):
    made = details(reader, paid, people, purpose='  Logo\n and   café  ', invoice='A\tB')
    assert made['claim']['purpose'] == 'Logo and café' and made['claim']['invoice'] == 'A B'


@pytest.mark.parametrize('changes, text', [
    ({'purpose': ''}, 'Say what the payment was for'),
    ({'purpose': 'x' * 121}, 'up to 120'),
    ({'invoice': 'x' * 41}, 'up to 40'),
    ({'purpose': 'pay‮evil'}, 'ordinary characters'),   # text that reverses what follows it
    ({'purpose': 'a​b'}, 'ordinary characters'),         # an invisible character
    ({'purpose': 5}, 'must be text'),
    ({'asset': 'DOGE'}, 'Signed receipts are for payments in SOL, USDC'),
    ({'asset': 'SOL'}, 'did not pay SOL'),
    ({'to': 'not an address'}, 'not a valid Solana wallet address'),
])
def test_details_that_cannot_be_signed_say_why(reader, paid, people, changes, text):
    with pytest.raises((SignedError, SolanaError), match=text):
        details(reader, paid, people, **changes)


def test_only_a_payment_from_someone_else_can_have_a_signed_receipt(reader, rpc, people):
    receiver, payer = people
    to = str(receiver.pubkey())
    with pytest.raises(SignedError, match='not a Solana transaction ID'):
        details(reader, 'x', people)
    with pytest.raises(SignedError, match='could not find this transaction'):
        details(reader, str(Signature.default()), people)
    failed = rpc.add(NOW, tokens=[(str(payer.pubkey()), 'USDC', -5), (to, 'USDC', 5)], err={'x': 1})
    with pytest.raises(SignedError, match='failed, so nothing was paid'):
        details(reader, failed, people)
    claimed = rpc.add(NOW, tokens=[(str(payer.pubkey()), 'USDC', -5), (to, 'USDC', 5)], payer=to)
    with pytest.raises(SignedError, match='You signed this transaction yourself'):
        details(reader, claimed, people)
    swap = rpc.add(NOW, tokens=[(to, 'USDT', -5), (to, 'USDC', 5), (address(), 'USDC', -5), (address(), 'USDT', 5)])
    with pytest.raises(SignedError, match='looks like a swap'):
        details(reader, swap, people)
    two = rpc.add(NOW, tokens=[(address(), 'USDC', -3), (address(), 'USDC', -2), (to, 'USDC', 5)])
    with pytest.raises(SignedError, match='more than one wallet'):
        details(reader, two, people)


# ------------------------------------------------------------------------------------- checking
def test_signed_by_both_sides(reader, paid, people):
    receiver, payer = people
    report = check(reader, document(details(reader, paid, people), to=receiver, payer=payer))
    assert report['overall'] == 'both' and report['signed'] == ['to', 'from']
    assert [c['status'] for c in report['checks']] == ['pass', 'pass', 'pass']
    assert 'received exactly 250.5 USDC' in report['checks'][0]['detail']


def test_signed_by_one_side_so_far(reader, paid, people):
    receiver, payer = people
    made = details(reader, paid, people)
    report = check(reader, document(made, to=receiver))
    assert report['overall'] == 'one' and status(report, 'Signed by the payer') == 'missing'
    report = check(reader, document(made, payer=payer))  # either side can sign first
    assert report['overall'] == 'one' and status(report, 'Signed by the receiver') == 'missing'


def test_another_computer_checks_it_without_anything_saved(rpc, paid, people):
    """Nothing about the receipt is kept: the link alone is enough."""
    receiver, payer = people
    made = details(fast_reader(rpc, Store()), paid, people)
    linked = document(made, to=receiver, payer=payer)
    assert check(fast_reader(rpc, Store()), copy.deepcopy(linked))['overall'] == 'both'


@pytest.mark.parametrize('field, value', [
    ('purpose', 'Something else'), ('invoice', 'INV-2026-015'), ('invoice', ''), ('amount', '25.05'),
])
def test_a_change_after_signing_fails(reader, paid, people, field, value):
    receiver, payer = people
    linked = document(details(reader, paid, people), to=receiver, payer=payer)
    linked['claim'][field] = value
    report = check(reader, linked)
    assert report['overall'] == 'problem'
    assert status(report, 'Signed by the receiver') == status(report, 'Signed by the payer') == 'fail'
    if field == 'amount':
        assert status(report, 'Payment on Solana') == 'fail'
        assert 'got 250.5 USDC in this transaction, not 25.05' in report['checks'][0]['detail']


def test_a_signature_from_another_wallet_fails(reader, paid, people):
    receiver, payer = people
    made = details(reader, paid, people)
    swapped = {'claim': made['claim'], 'signatures': {'to': sign(payer, made['message']),
                                                      'from': sign(receiver, made['message'])}}
    report = check(reader, swapped)
    assert report['overall'] == 'problem' and report['signed'] == []
    stranger = check(reader, {'claim': made['claim'], 'signatures': {'to': sign(Keypair(), made['message'])}})
    assert status(stranger, 'Signed by the receiver') == 'fail'


def test_signed_details_for_a_payment_that_did_not_happen_fail(reader, rpc, paid, people):
    """Signatures alone prove nothing about money: the payment must be on Solana, as described."""
    receiver, payer = people
    made = details(reader, paid, people)
    other = rpc.pay(str(receiver.pubkey()), 'USDC', 250_500_000, NOW - HOUR)  # the same amount, from someone else
    claim = {**made['claim'], 'tx': other}
    text = message(claim)
    report = check(reader, {'claim': claim, 'signatures': {'to': sign(receiver, text), 'from': sign(payer, text)}})
    assert report['overall'] == 'problem' and status(report, 'Payment on Solana') == 'fail'
    assert 'not from' in report['checks'][0]['detail']
    assert status(report, 'Signed by the receiver') == status(report, 'Signed by the payer') == 'pass'
    missing = {**made['claim'], 'tx': str(Signature.default())}
    text = message(missing)
    report = check(reader, {'claim': missing, 'signatures': {'to': sign(receiver, text)}})
    assert status(report, 'Payment on Solana') == 'fail' and 'not found' in report['checks'][0]['detail']


def test_when_solana_cannot_be_read_the_receipt_is_not_verified(reader, rpc, paid, people):
    receiver, payer = people
    linked = document(details(reader, paid, people), to=receiver, payer=payer)
    rpc.genesis = 'another network'
    later = fast_reader(rpc, Store())
    report = check(later, linked)
    assert report['overall'] == 'incomplete' and status(report, 'Payment on Solana') == 'unknown'


def test_anyone_can_check_a_signature_without_walletslip(reader, paid, people):
    """The signature is plain Ed25519 over the text's UTF-8 bytes, in base58, by the wallet's address."""
    receiver, _ = people
    made = details(reader, paid, people)
    linked = document(made, to=receiver)
    assert Signature.from_string(linked['signatures']['to']).verify(Pubkey.from_string(made['claim']['to']),
                                                                    made['message'].encode())


BROKEN = {
    'not an object': lambda d: [],
    'extra field': lambda d: {**d, 'extra': 1},
    'no signatures': lambda d: {**d, 'signatures': {}},
    'empty signatures': lambda d: {**d, 'signatures': {'to': '', 'from': ''}},
    'another role': lambda d: {**d, 'signatures': {'witness': d['signatures']['to']}},
    'another role as well': lambda d: {**d, 'signatures': {**d['signatures'], 'witness': d['signatures']['to']}},
    'signature not base58': lambda d: {**d, 'signatures': {'to': 'not a signature'}},
    'signature is a number': lambda d: {**d, 'signatures': {'to': 5}},
    'extra claim field': lambda d: {**d, 'claim': {**d['claim'], 'extra': 1}},
    'missing claim field': lambda d: {**d, 'claim': {k: v for k, v in d['claim'].items() if k != 'invoice'}},
    'version is true': lambda d: {**d, 'claim': {**d['claim'], 'version': True}},
    'payer is the receiver': lambda d: {**d, 'claim': {**d['claim'], 'from': d['claim']['to']}},
    'bad address': lambda d: {**d, 'claim': {**d['claim'], 'from': 'x'}},
    'unknown asset': lambda d: {**d, 'claim': {**d['claim'], 'asset': 'DOGE'}},
    'amount with extra zeros': lambda d: {**d, 'claim': {**d['claim'], 'amount': '250.50'}},
    'amount too precise': lambda d: {**d, 'claim': {**d['claim'], 'amount': '1.0000001'}},
    'amount of nothing': lambda d: {**d, 'claim': {**d['claim'], 'amount': '0'}},
    'amount as a number': lambda d: {**d, 'claim': {**d['claim'], 'amount': 250.5}},
    'negative amount': lambda d: {**d, 'claim': {**d['claim'], 'amount': '-250.5'}},
    'no purpose': lambda d: {**d, 'claim': {**d['claim'], 'purpose': ''}},
    'hidden characters': lambda d: {**d, 'claim': {**d['claim'], 'purpose': 'a‮b'}},
    'two lines': lambda d: {**d, 'claim': {**d['claim'], 'invoice': 'a\nb'}},
    'bad transaction': lambda d: {**d, 'claim': {**d['claim'], 'tx': 'x'}},
}


@pytest.mark.parametrize('name', BROKEN)
def test_links_from_anyone_are_checked_before_use(reader, paid, people, name):
    receiver, _ = people
    good = document(details(reader, paid, people), to=receiver)
    with pytest.raises(SignedError, match='not a WalletSlip signed receipt'):
        check(reader, BROKEN[name](copy.deepcopy(good)))


def test_another_version_says_so(reader, paid, people):
    receiver, _ = people
    good = document(details(reader, paid, people), to=receiver)
    with pytest.raises(SignedError, match='different version'):
        parse({**good, 'claim': {**good['claim'], 'version': 2}})


# ------------------------------------------------------------------------------------- on the receipt page
def test_a_receipt_says_who_can_sign_it(reader, prices, paid, people):
    receiver, payer = people
    for wallet in ('', str(receiver.pubkey())):  # from either side
        made = build(reader, prices, paid, wallet=wallet)
        assert made['signing'] == {'to': str(receiver.pubkey()), 'from': str(payer.pubkey()), 'asset': 'USDC',
                                   'amount': '250.5'}
        assert made['signing_problem'] == ''


def test_a_receipt_says_why_it_cannot_be_signed(reader, prices, rpc):
    me = address()
    swap = rpc.add(NOW, tokens=[(me, 'USDT', -5), (me, 'USDC', 5), (address(), 'USDC', -5), (address(), 'USDT', 5)],
                   payer=me)
    made = build(reader, prices, swap, wallet=me)
    assert made['signing'] is None and 'simple payments' in made['signing_problem']
    odd = rpc.pay_token(me, address(), 5, NOW)  # a token that WalletSlip does not count as income
    made = build(reader, prices, odd, wallet=me)
    assert made['signing'] is None and made['signing_problem'] == signed.SUPPORTED


# ------------------------------------------------------------------------------------- in an income statement
def statement_with(reader, prices, receiver, ids_and_receipts):
    return statement.build(reader, prices, wallet=str(receiver.pubkey()), first='2026-11-01', last='2026-11-30',
                           currency='usd', today=TODAY,
                           selected=[{'id': i, 'label': '', **({'receipt': r} if r else {})}
                                     for i, r in ids_and_receipts])


@pytest.fixture
def in_november(rpc, people):
    receiver, payer = people
    return rpc.pay(str(receiver.pubkey()), 'USDC', 250_500_000, DAY, sender=str(payer.pubkey()))


def attached(reader, paid, people, *, both=True):
    receiver, payer = people
    made = details(reader, paid, people)
    linked = document(made, to=receiver, payer=payer if both else None)
    return {'from': made['claim']['from'], 'invoice': made['claim']['invoice'], 'purpose': made['claim']['purpose'],
            'signatures': linked['signatures']}


def test_a_statement_keeps_a_payments_signed_receipt_and_checks_it(reader, prices, rpc, people, in_november):
    receiver, payer = people
    other = rpc.pay(str(receiver.pubkey()), 'SOL', 10 ** 9, DAY + HOUR)
    made = statement_with(reader, prices, receiver, [(f'{in_november}:USDC', attached(reader, in_november, people)),
                                                     (f'{other}:SOL', None)])
    rows = made['payload']['payments']
    assert made['payload']['version'] == 2
    assert rows[0]['receipt']['purpose'] == 'Website design, November' and 'receipt' not in rows[1]
    assert rows[0]['receipt']['signatures']['from'] and rows[0]['receipt']['from'] == str(payer.pubkey())
    document_ = {'payload': made['payload'], 'signature': statement_sign(receiver, made['message'])}
    report = statement.verify(reader, prices, document_)
    assert report['overall'] == 'verified'
    assert status(report, 'Signed receipts') == 'pass'
    assert '1 payment has a signed receipt, 1 signed by both sides' in report['checks'][-2]['detail']


def statement_sign(keypair, text):
    import base64
    return base64.b64encode(bytes(keypair.sign_message(text.encode()))).decode()


def test_a_statement_says_when_a_receipt_has_one_side_so_far(reader, prices, people, in_november):
    receiver, _ = people
    made = statement_with(reader, prices, receiver, [(f'{in_november}:USDC',
                                                      attached(reader, in_november, people, both=False))])
    report = statement.verify(reader, prices, {'payload': made['payload'], 'signature': ''})
    assert '1 by one side so far' in next(c['detail'] for c in report['checks'] if c['name'] == 'Signed receipts')


def test_a_receipt_that_does_not_match_its_payment_is_refused(reader, prices, rpc, people, in_november):
    receiver, payer = people
    good = attached(reader, in_november, people)
    for wrong in ({**good, 'purpose': 'Changed'}, {**good, 'from': address()}, {**good, 'extra': 1},
                  {**good, 'signatures': {}}, 'a receipt'):
        with pytest.raises(SignedError, match='does not match its payment'):
            statement_with(reader, prices, receiver, [(f'{in_november}:USDC', wrong)])
    # the owner's own second wallet cannot sign as the payer, even with valid signatures
    mine = Keypair()
    claim = signed.claim_in_statement(str(receiver.pubkey()), in_november, 'USDC', '250.5', {**good, 'from': str(
        mine.pubkey())})
    text = message(claim)
    with pytest.raises(SignedError, match='does not match its payment'):
        statement_with(reader, prices, receiver, [(f'{in_november}:USDC', {**good, 'from': str(mine.pubkey()),
                                                                          'signatures': {'to': sign(receiver, text),
                                                                                         'from': sign(mine, text)}})])
    # a receipt for one payment cannot be moved to another, even of the same amount from the same payer
    again = rpc.pay(str(receiver.pubkey()), 'USDC', 250_500_000, DAY + HOUR, sender=str(payer.pubkey()))
    with pytest.raises(SignedError, match='does not match its payment'):
        statement_with(reader, prices, receiver, [(f'{again}:USDC', good)])


def test_checking_a_statement_catches_a_changed_receipt(reader, prices, people, in_november):
    receiver, _ = people
    made = statement_with(reader, prices, receiver, [(f'{in_november}:USDC', attached(reader, in_november, people))])
    payload = copy.deepcopy(made['payload'])
    payload['payments'][0]['receipt']['purpose'] = 'Changed after signing'
    report = statement.verify(reader, prices, {'payload': payload, 'signature': statement_sign(
        receiver, statement.message(payload))})  # even if the owner signs the changed statement again
    assert report['overall'] == 'problem' and status(report, 'Signed receipts') == 'fail'


def test_old_statements_still_check_and_cannot_carry_receipts(reader, prices, rpc, people, in_november):
    receiver, _ = people
    made = statement_with(reader, prices, receiver, [(f'{in_november}:USDC', None)])
    old = {**made['payload'], 'version': 1}
    report = statement.verify(reader, prices, {'payload': old, 'signature': statement_sign(
        receiver, statement.message(old))})
    assert report['overall'] == 'verified'
    with_receipt = statement_with(reader, prices, receiver, [(f'{in_november}:USDC',
                                                              attached(reader, in_november, people))])
    old = {**with_receipt['payload'], 'version': 1}
    with pytest.raises(statement.StatementError, match='damaged'):
        statement.verify(reader, prices, {'payload': old, 'signature': ''})


# ------------------------------------------------------------------------------------- the web app
def test_the_web_app_makes_and_checks_signed_receipts(client, rpc, people):
    receiver, payer = people
    paid = rpc.pay(str(receiver.pubkey()), 'USDC', 250_500_000, NOW - HOUR, sender=str(payer.pubkey()))
    answer = client.post('/api/receipt/claim', json={'signature': paid, 'to': str(receiver.pubkey()), 'asset': 'USDC',
                                                      'invoice': 'INV-1', 'purpose': 'Logo'})
    assert answer.status_code == 200
    made = answer.json()
    linked = {'claim': made['claim'], 'signatures': {'to': sign(receiver, made['message']),
                                                     'from': sign(payer, made['message'])}}
    report = client.post('/api/receipt/check', json=linked).json()
    assert report['overall'] == 'both' and report['message'] == made['message']
    refused = client.post('/api/receipt/claim', json={'signature': paid, 'to': str(receiver.pubkey()),
                                                       'asset': 'USDC', 'purpose': ''})
    assert refused.status_code == 422 and refused.json() == {'error': 'Say what the payment was for.'}
    damaged = client.post('/api/receipt/check', json={'claim': {}, 'signatures': {}})
    assert damaged.status_code == 422 and 'not a WalletSlip signed receipt' in damaged.json()['error']
    assert client.get(f'/api/receipt/{paid}').json()['signing']['from'] == str(payer.pubkey())


def test_nothing_from_a_signed_receipt_is_kept(client, rpc, people, store):
    """Only public transactions and prices are cached: never the invoice or what it was for."""
    receiver, payer = people
    paid = rpc.pay(str(receiver.pubkey()), 'USDC', 250_500_000, NOW - HOUR, sender=str(payer.pubkey()))
    made = client.post('/api/receipt/claim', json={'signature': paid, 'to': str(receiver.pubkey()), 'asset': 'USDC',
                                                    'invoice': 'SECRET-INVOICE-7', 'purpose': 'Private purpose'}).json()
    client.post('/api/receipt/check', json={'claim': made['claim'], 'signatures': {'to': sign(receiver,
                                                                                               made['message'])}})
    rows = store._db.execute('SELECT key, value FROM cache').fetchall()
    assert rows and not any('SECRET-INVOICE-7' in f'{k}{v}' or 'Private purpose' in f'{k}{v}' for k, v in rows)


def test_prices_are_not_needed_to_check_signatures(rpc, gecko, paid, people):
    """Checking a signed receipt reads Solana only, so CoinGecko being busy cannot stop it."""
    receiver, payer = people
    reader = fast_reader(rpc, Store())
    linked = document(details(reader, paid, people), to=receiver, payer=payer)
    gecko.calls.clear()
    assert check(reader, linked)['overall'] == 'both' and gecko.calls == []


def test_a_receipt_signed_by_a_wallet_that_did_not_pay_fails_the_statement_check(reader, prices, people, in_november):
    """The owner cannot have another wallet of theirs sign as the payer: the payer must be the payment's sender."""
    receiver, _ = people
    made = statement_with(reader, prices, receiver, [(f'{in_november}:USDC', attached(reader, in_november, people))])
    payload = copy.deepcopy(made['payload'])
    mine = Keypair()
    row = payload['payments'][0]
    row['receipt']['from'] = str(mine.pubkey())
    text = message(signed.claim_in_statement(payload['wallet'], row['signature'], row['asset'], row['amount'],
                                             row['receipt']))
    row['receipt']['signatures'] = {'to': sign(receiver, text), 'from': sign(mine, text)}  # both valid signatures
    report = statement.verify(reader, prices, {'payload': payload, 'signature': statement_sign(
        receiver, statement.message(payload))})
    assert status(report, 'Payments on Solana') == 'pass'           # the payment itself is untouched
    assert status(report, 'Signed receipts') == 'fail' and report['overall'] == 'problem'
