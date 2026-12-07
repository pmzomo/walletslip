"""Reading payments: nothing may be missed, and nothing may make income look bigger than it was."""
import threading

import pytest
from chainkit.constants import TOKEN_2022_PROGRAM, TOKEN_PROGRAM
from chainkit.rpc import RpcError

from walletslip import solana
from walletslip.assets import ASSETS, BY_SYMBOL
from walletslip.solana import EXCHANGE, OWN_ACTION, OWN_TRANSFER, PAYMENT, TWO_WAY, SolanaError, TooMany

from .conftest import address, fast_reader, ts

START, END = ts('2026-11-01'), ts('2026-12-01')
DAY = ts('2026-11-10T09:30:00')


def scan(reader, wallet, own=()):
    return reader.scan(wallet, START, END, frozenset(own))


@pytest.mark.parametrize('symbol', [a.symbol for a in ASSETS])
@pytest.mark.parametrize('version', ['legacy', 0, 1])
def test_every_asset_is_read_in_every_transaction_version(reader, rpc, symbol, version):
    wallet, sender = address(), address()
    signature = rpc.pay(wallet, symbol, 123_456_789, DAY, sender)
    rpc.txs[signature]['version'] = version
    [payment] = scan(reader, wallet)
    assert (payment.signature, payment.symbol, payment.atomic, payment.received_at, payment.senders, payment.kind) == \
        (signature, symbol, 123_456_789, DAY, (sender,), PAYMENT)


def test_fake_tokens_and_the_wrong_token_program_never_count(reader, rpc):
    wallet = address()
    rpc.add(DAY, tokens=[(address(), (address(), TOKEN_PROGRAM), -5), (wallet, (address(), TOKEN_PROGRAM), 5)])
    rpc.add(DAY, tokens=[(wallet, (BY_SYMBOL['USDC'].mint, TOKEN_2022_PROGRAM), 10 ** 9)])
    rpc.add(DAY, tokens=[(wallet, (BY_SYMBOL['PYUSD'].mint, TOKEN_PROGRAM), 10 ** 9)])
    assert scan(reader, wallet) == []


def test_failed_transactions_and_other_peoples_payments_never_count(reader, rpc):
    wallet, other = address(), address()
    rpc.add(DAY, tokens=[(address(), 'USDC', -5), (wallet, 'USDC', 5)], err={'InstructionError': [0, 'x']})
    rpc.add(DAY, tokens=[(address(), 'USDC', -7), (other, 'USDC', 7)], listed_for=(wallet,))
    assert scan(reader, wallet) == []


@pytest.mark.parametrize('symbol', [a.symbol for a in ASSETS])
def test_a_failed_payment_cannot_be_chosen_or_checked_directly(reader, rpc, symbol):
    """The scan skips failed transactions early, but building and checking read each payment on its own."""
    wallet = address()
    failed = rpc.pay(wallet, symbol, 5, DAY)
    rpc.txs[failed]['meta']['err'] = {'InstructionError': [0, 'x']}
    assert reader.payment(wallet, failed, symbol) is None


def test_swaps_are_not_income(reader, rpc):
    wallet, pool = address(), address()
    rpc.add(DAY, sol={wallet: -10 ** 9, pool: 10 ** 9}, tokens=[(pool, 'USDC', -150), (wallet, 'USDC', 150)],
            payer=wallet)
    rpc.add(DAY, tokens=[(wallet, (address(), TOKEN_PROGRAM), -99), (wallet, 'USDT', 150), (pool, 'USDT', -150)],
            payer=wallet)
    rpc.add(DAY, sol={wallet: 10 ** 9, pool: -10 ** 9}, tokens=[(wallet, 'USDC', -150), (pool, 'USDC', 150)],
            payer=wallet)
    # Someone else can send the transaction for the wallet (a gasless swap), and it is still a swap.
    rpc.add(DAY, tokens=[(wallet, (address(), TOKEN_PROGRAM), -99), (wallet, 'EURC', 5), (pool, 'EURC', -5)],
            payer=address(), signers=(wallet,))
    assert [p.kind for p in scan(reader, wallet)] == [EXCHANGE] * 4


def test_things_the_wallet_signed_itself_need_a_check(reader, rpc):
    wallet, app = address(), address()
    rpc.add(DAY, tokens=[(app, 'USDC', -5_000_000), (wallet, 'USDC', 5_000_000)], payer=wallet)
    rpc.add(DAY, sol={wallet: 2_039_280}, payer=wallet)                     # rent back from a closed account
    assert [p.kind for p in scan(reader, wallet)] == [OWN_ACTION, OWN_ACTION]


def test_moving_money_between_your_own_wallets_is_not_income(reader, rpc):
    wallet, mine, client = address(), address(), address()
    rpc.pay(wallet, 'USDC', 50, DAY, mine)
    rpc.pay(wallet, 'SOL', 70, DAY + 60, mine)
    rpc.pay(wallet, 'USDC', 90, DAY + 120, client)
    assert [p.kind for p in scan(reader, wallet, [mine])] == [OWN_TRANSFER, OWN_TRANSFER, PAYMENT]
    assert [p.kind for p in scan(reader, wallet)] == [PAYMENT] * 3           # nothing shows that it is theirs


@pytest.mark.parametrize('symbol', ['USDC', 'PYUSD', 'SOL'])
def test_money_that_goes_back_and_forth_needs_a_check(reader, rpc, symbol):
    wallet, friend = address(), address()
    rpc.pay(wallet, symbol, 500, DAY, friend)
    if symbol == 'SOL':
        rpc.add(DAY + 60, sol={wallet: -400, friend: 400}, payer=wallet)
    else:
        rpc.add(DAY + 60, tokens=[(wallet, symbol, -400), (friend, symbol, 400)], payer=wallet)
    assert [p.kind for p in scan(reader, wallet)] == [TWO_WAY]


def test_the_network_fee_does_not_change_the_amount(reader, rpc):
    wallet = address()
    rpc.add(DAY, sol={wallet: 700}, payer=wallet, fee=999_999)
    [payment] = scan(reader, wallet)
    assert payment.atomic == 700 and payment.kind == OWN_ACTION


def test_one_transaction_can_pay_two_assets(reader, rpc):
    wallet, sender = address(), address()
    rpc.add(DAY, tokens=[(sender, 'USDC', -5), (wallet, 'USDC', 5), (sender, 'PYUSD', -6), (wallet, 'PYUSD', 6)],
            payer=sender)
    found = scan(reader, wallet)
    assert {(p.symbol, p.atomic) for p in found} == {('USDC', 5), ('PYUSD', 6)} and len({p.id for p in found}) == 2


def test_payments_to_closed_and_extra_token_accounts_are_found(reader, rpc):
    wallet, sender = address(), address()
    tokens = [(sender, 'USDC', -5), (wallet, 'USDC', 5)]
    rpc.add(DAY, tokens=tokens, payer=sender, listed_for=(solana._account(wallet, BY_SYMBOL['USDC']),))
    extra = address()
    rpc.extra_accounts[wallet, BY_SYMBOL['USDC'].mint] = [extra]
    rpc.add(DAY, tokens=tokens, payer=sender, listed_for=(extra,))
    newer = solana._account(wallet, BY_SYMBOL['PYUSD'])
    rpc.add(DAY, tokens=[(sender, 'PYUSD', -5), (wallet, 'PYUSD', 5)], payer=sender, listed_for=(newer,))
    assert len(scan(reader, wallet)) == 3


def test_only_the_chosen_period_counts_and_the_end_is_not_included(reader, rpc):
    wallet = address()
    for when in (START - 1, START, END - 1, END):
        rpc.pay(wallet, 'USDC', 5, when)
    assert [p.received_at for p in scan(reader, wallet)] == [START, END - 1]


def test_the_period_is_checked_again_when_the_list_has_no_times(reader, rpc):
    wallet = address()
    for when in (START - 1, START, END - 1, END):
        rpc.pay(wallet, 'USDC', 5, when)
    for rows in rpc.by_address.values():
        for row in rows:
            row['blockTime'] = None
    assert [p.received_at for p in scan(reader, wallet)] == [START, END - 1]


def test_paging_reads_every_page(reader, rpc, monkeypatch):
    monkeypatch.setattr(solana, 'PAGE', 3)
    wallet = address()
    for n in range(10):
        rpc.pay(wallet, 'USDC', n + 1, DAY + n)
    assert [p.atomic for p in scan(reader, wallet)] == list(range(1, 11))


def test_too_much_activity_is_an_error_and_never_a_partial_answer(reader, rpc, monkeypatch):
    wallet = address()
    for n in range(6):
        rpc.pay(wallet, 'USDC', 5, DAY + n)
    monkeypatch.setattr(solana, 'MAX_TRANSACTIONS', 5)
    with pytest.raises(TooMany, match='more than 5'):
        scan(reader, wallet)
    monkeypatch.setattr(solana, 'MAX_TRANSACTIONS', 500)
    monkeypatch.setattr(solana, 'PAGE', 2)
    monkeypatch.setattr(solana, 'MAX_PAGES', 2)
    with pytest.raises(TooMany, match='too much activity'):
        scan(reader, wallet)


# ------------------------------------------------------------------------------------- an unreliable network
def test_a_listed_payment_is_never_skipped(reader, rpc):
    wallet = address()
    slow = rpc.pay(wallet, 'USDC', 5, DAY)
    rpc.pay(wallet, 'USDC', 6, DAY + 1)
    rpc.hidden[slow] = 2                                                     # the node catches up
    assert len(scan(reader, wallet)) == 2
    fresh = rpc.pay(wallet, 'USDC', 7, DAY + 2)
    rpc.hidden[fresh] = 99                                                   # it never catches up
    with pytest.raises(SolanaError, match='Nothing was left out'):
        scan(reader, wallet)


def test_busy_nodes_are_retried_and_other_errors_stop_the_scan(reader, rpc):
    wallet = address()
    rpc.pay(wallet, 'USDC', 5, DAY)
    rpc.errors = [RpcError('HTTP 429', transient=True)] * 3
    assert len(scan(reader, wallet)) == 1
    rpc.pay(wallet, 'USDC', 6, DAY)
    rpc.errors = [RpcError('HTTP 429', transient=True)] * 99
    with pytest.raises(SolanaError, match='busy'):
        scan(reader, wallet)
    rpc.errors = []
    rpc.errors = [RpcError('Failed to query long-term storage; please try again', code=code)
                  for code in (-32019, -32005, None)]                        # found with real data
    assert len(scan(reader, wallet)) == 2
    rpc.pay(wallet, 'USDC', 7, DAY)
    rpc.errors = [RpcError('version (1) is not supported', code=-32015)]
    with pytest.raises(SolanaError, match='refused'):
        scan(reader, wallet)


def test_a_big_scan_stays_under_the_public_servers_limit(rpc, store):
    """The public server allows 40 calls of one kind every 10 seconds (found with real data)."""
    wallet, reader, times, refused = address(), fast_reader(rpc, store), [], []
    for n in range(150):
        rpc.pay(wallet, 'USDC', 5, DAY + n)
    real = rpc.transaction

    def limited(signature, commitment='finalized'):
        now = reader._pace.clock()
        if sum(t > now - 10 for t in times) >= 40:
            refused.append(now)
            raise RpcError('HTTP 429', transient=True)
        times.append(now)
        return real(signature, commitment)

    rpc.transaction = limited
    assert len(scan(reader, wallet)) == 150 and refused == []


def test_one_slow_down_pauses_every_worker(rpc, store):
    reader = fast_reader(rpc, store)
    reader._pace.wait()
    start = reader._pace.clock()
    reader._pace.slow_down(8)
    reader._pace.slow_down(1)                                                # never shortens the wait
    reader._pace.wait()
    assert reader._pace.clock() - start == pytest.approx(8)


def test_a_missing_time_or_incomplete_balances_stop_the_scan(reader, rpc):
    wallet = address()
    rpc.add(DAY, tokens=[(address(), 'USDC', -5), (wallet, 'USDC', 5)], block_time=False)
    with pytest.raises(SolanaError, match='time of one transaction'):
        scan(reader, wallet)
    other = address()
    bad = rpc.pay(other, 'USDC', 5, DAY)
    rpc.txs[bad]['meta']['postBalances'].pop()
    with pytest.raises(SolanaError, match='incomplete'):
        scan(reader, other)


def test_the_wrong_network_or_transaction_is_refused(reader, rpc):
    wallet = address()
    first, second = rpc.pay(wallet, 'USDC', 5, DAY), rpc.pay(wallet, 'USDC', 9_000, DAY)
    rpc.txs[first] = rpc.txs[second]
    with pytest.raises(SolanaError, match='wrong transaction'):
        reader.payment(wallet, first, 'USDC')
    rpc.genesis = 'devnet'
    with pytest.raises(SolanaError, match='not connected to Solana mainnet'):
        scan(fast_reader(rpc, reader.store), wallet)


def test_final_transactions_are_cached_and_missing_ones_are_not(reader, rpc):
    wallet = address()
    signature = rpc.pay(wallet, 'USDC', 5, DAY)
    assert reader.payment(wallet, signature, 'USDC') == reader.payment(wallet, signature, 'USDC')
    assert rpc.reads == 1 and reader.payment(wallet, signature, 'SOL') is None
    later = rpc.pay(wallet, 'USDC', 6, DAY)
    rpc.hidden[later] = 1
    assert reader.payment(wallet, later, 'USDC') is None and reader.payment(wallet, later, 'USDC').atomic == 6


def test_stopping_early_stops_reading(reader, rpc):
    """The fake server answers at once, so without a hold the four workers could read all 40 before the stop. Reads
    after the first four wait until the visitor has left, as slow network reads would."""
    wallet = address()
    for n in range(40):
        rpc.pay(wallet, 'USDC', 5, DAY + n)
    left = threading.Event()
    real = rpc.transaction

    def slow(signature, commitment='finalized'):
        if rpc.reads >= 4:
            left.wait(5)
        return real(signature, commitment)

    def stop(step, done, total):
        if done == 3:
            left.set()
            raise SolanaError('stopped')

    rpc.transaction = slow
    with pytest.raises(SolanaError, match='stopped'):
        reader.scan(wallet, START, END, frozenset(), stop)
    assert rpc.reads < 20  # far from all 40: only reads already started finish after the stop


@pytest.mark.parametrize('text', ['', 'hello', '0x742d35Cc6634C0532925a3b844Bc454e4438f44e', 'l' * 40, None, 5])
def test_bad_addresses_are_refused(text):
    with pytest.raises(SolanaError, match='not a valid Solana wallet'):
        solana.clean_address(text)


def test_a_long_running_store_clears_out_what_has_expired_by_itself():
    """Expired entries were only removed when the server started, so a server left running kept every one."""
    from walletslip.store import Store
    now = [100.0]
    store = Store(clock=lambda: now[0])
    store.put('old', 1, 10)
    now[0] = 200.0
    store.put('new', 2, 10_000)                        # within the hour: nothing is cleared yet
    assert store._db.execute('SELECT COUNT(*) FROM cache').fetchone()[0] == 2
    now[0] = 100.0 + 3601
    store.put('later', 3, 10_000)                      # an hour on: the expired one goes
    assert store._db.execute('SELECT key FROM cache ORDER BY key').fetchall() == [('later',), ('new',)]
    assert store.get('new') == 2 and store.get('later') == 3 and store.get('old') is None
