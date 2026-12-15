"""The website: complete scans, clear errors, sensible limits, and nothing personal saved."""
import json
import re
import shutil
import subprocess
import threading
import time
from decimal import Decimal
from pathlib import Path

import pytest
import requests
import uvicorn
from fastapi.testclient import TestClient

from walletslip import statement, web
from walletslip.assets import ASSETS, CURRENCIES, TODAY_ONLY
from walletslip.solana import Reader, SolanaError
from walletslip.web import Settings, create_app

from .conftest import NOW, TODAY, address, reply, sign, ts

DAY = ts('2026-11-10T09:30:00')
STATIC = Path(web.STATIC)
REAL_PERIOD = statement.period
PERIOD = {'first': '2026-11-01', 'last': '2026-11-30', 'currency': 'usd'}


def wait_for(check, seconds=8):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, 'it took too long'
        time.sleep(0.05)


def scan(client, wallet, **changes):
    response = client.post('/api/scan', json={'wallet': wallet, **PERIOD, **changes})
    assert response.status_code == 200, response.text
    events = [json.loads(line) for line in response.text.splitlines()]
    return events, events[-1]


def test_the_whole_journey_from_scan_to_verified(client, rpc, owner):
    wallet, pool = str(owner.pubkey()), address()
    rpc.pay(wallet, 'USDC', 1_500_000_000, DAY)
    rpc.pay(wallet, 'SOL', 1_000, DAY + 60)                                  # spam dust
    rpc.add(DAY + 90, sol={wallet: -10 ** 9, pool: 10 ** 9},
            tokens=[(pool, 'USDC', -150_000_000), (wallet, 'USDC', 150_000_000)], payer=wallet)
    events, last = scan(client, wallet)
    assert [e['step'] for e in events[:-1]][0] == 'accounts' and events[-2]['step'] == 'prices'
    pay, dust, swap = last['result']['payments']
    assert (pay['value'], pay['suggested'], pay['reason']) == ('1499.70', True, '')
    assert not dust['suggested'] and 'tiny amount' in dust['reason']
    assert not swap['suggested'] and swap['kind'] == 'exchange'
    assert last['result']['today'] == {'USDC': '0.9998', 'SOL': '150.123456789'}
    made = client.post('/api/statement', json={'wallet': wallet, **PERIOD, 'name': 'Amina', 'selected': [
        {'id': pay['id'], 'label': 'Design work'}]}).json()
    assert made['payload']['totals']['value'] == '1499.70'
    document = {'payload': made['payload'], 'signature': sign(owner, made['message']),
                'fingerprint': made['fingerprint']}
    report = client.post('/api/verify', json=document).json()
    assert report['overall'] == 'verified' and report['fingerprint'] == made['fingerprint']


def test_a_missing_price_is_explained_and_never_selected(client, rpc, gecko):
    wallet = address()
    rpc.pay(wallet, 'USDC', 5_000_000, DAY)
    gecko.replies = [reply('{}', 404)]
    row = scan(client, wallet)[1]['result']['payments'][0]
    assert (row['value'], row['price'], row['suggested']) == (None, None, False) and row['price_problem']


def test_a_stablecoin_away_from_its_peg_is_pointed_out(client, rpc, gecko):
    wallet = address()
    rpc.pay(wallet, 'USDC', 1_000_000_000, ts('2026-11-10T09:00:00'))
    gecko.special = {('usd-coin', ts('2026-11-10T09:00:00')): '0.8774'}
    row = scan(client, wallet)[1]['result']['payments'][0]
    assert row['value'] == '877.40' and row['note'] == 'USDC was worth 0.8774 USD then, not 1.' and row['suggested']


def test_a_failed_scan_ends_with_an_error_and_no_list(client, rpc):
    wallet = address()
    rpc.hidden[rpc.pay(wallet, 'USDC', 5, DAY)] = 99
    events, last = scan(client, wallet)
    assert 'Nothing was left out' in last['error'] and not any('result' in e for e in events)


def test_unexpected_errors_never_show_details_or_hang(client, reader, monkeypatch):
    def explode(*args):
        raise RuntimeError('secret-path')

    monkeypatch.setattr(reader, 'scan', explode)
    monkeypatch.setattr(threading, 'excepthook', lambda args: None)
    for _ in range(5):                                                       # each failed scan frees its place
        events, last = scan(client, address())
        assert last == events[0] and 'Nothing was saved' in last['error'] and 'secret-path' not in str(events)


@pytest.mark.parametrize('change', [{'wallet': 'x'}, {'own_wallets': ['x']}, {'currency': 'ugx'}, {'first': ''},
                                    {'last': '2026-12-02'}, {'wallet': 'x' * 101}, {'own_wallets': ['a'] * 6},
                                    {'wallet': None}])
def test_bad_scans_are_refused_before_reading_solana(client, rpc, change):
    response = client.post('/api/scan', json={'wallet': address(), **PERIOD, **change})
    assert response.status_code == 422 and response.json()['error'] and rpc.reads == 0


def test_bad_statements_and_files_are_explained(client):
    body = {'wallet': address(), **PERIOD, 'selected': []}
    assert 'at least one payment' in client.post('/api/statement', json=body).json()['error']
    too_many = [{'id': str(n)} for n in range(201)]
    assert client.post('/api/statement', json={**body, 'selected': too_many}).status_code == 422
    assert 'not a WalletSlip statement' in client.post('/api/verify', json={'a': 1}).json()['error']
    for content in (b'[]', b'nonsense', b'{"a":' * 5000):
        answer = client.post('/api/verify', content=content, headers={'content-type': 'application/json'})
        assert answer.status_code in {400, 422} and answer.json()['error']
    assert client.get('/nothing-here').json()['error'] == 'This page does not exist.'


def test_busy_prices_say_to_try_again(client, rpc, gecko):
    wallet = address()
    signature = rpc.pay(wallet, 'USDC', 5_000_000, DAY)
    gecko.replies = [reply('{}', 429)] * 3
    response = client.post('/api/statement', json={'wallet': wallet, **PERIOD, 'selected': [
        {'id': f'{signature}:USDC'}]})
    assert response.status_code == 503 and 'try again' in response.json()['error']


def test_today_only_currencies(client):
    assert client.get('/api/rate/ugx').json() == {'code': 'ugx', 'per_usd': '3700'}
    assert client.get('/api/rate/kes').json() == {'code': 'kes', 'per_usd': '129.2'}   # today's rate, for reference
    for code in ('usd', 'xyz', 'KES'):
        assert client.get(f'/api/rate/{code}').status_code == 422
    options = client.get('/api/options').json()
    assert options['currencies'] == CURRENCIES and options['today_only'] == TODAY_ONLY
    assert not set(CURRENCIES) & set(TODAY_ONLY) and len(options['assets']) == len(ASSETS)


# ------------------------------------------------------------------------------------- limits and privacy
def test_big_files_are_refused_even_without_a_stated_size(client):
    def pieces():
        for _ in range(30):
            yield b'x' * 50_000

    assert client.post('/api/verify', content=b'x' * 1_000_001).status_code == 413
    assert client.post('/api/verify', content=pieces()).status_code == 413


def test_each_visitor_is_limited_and_only_a_trusted_proxy_can_name_them(reader, prices):
    def app(**changes):
        return TestClient(create_app(Settings(cache=':memory:', requests_per_minute=3, **changes), reader, prices))

    def post(client, ip):
        return client.post('/api/verify', json={}, headers={'x-real-ip': ip}).status_code

    plain = app()
    assert [post(plain, f'203.0.113.{n}') for n in range(4)] == [422, 422, 422, 429]
    proxied = app(trust_proxy=True)
    assert [post(proxied, f'203.0.113.{n}') for n in range(5)] == [422] * 5
    assert plain.get('/healthz').json() == {'ok': True}


def test_only_a_few_big_jobs_run_at_once(reader, prices, rpc, monkeypatch):
    client = TestClient(create_app(Settings(cache=':memory:', scans_at_once=1), reader, prices))
    started, release = threading.Event(), threading.Event()

    def slow(*args):
        started.set()
        release.wait(5)
        raise SolanaError('done')

    monkeypatch.setattr(reader, 'scan', slow)
    first = threading.Thread(target=scan, args=(client, address()))
    first.start()
    assert started.wait(5)
    for path, body in (('/api/scan', {'wallet': address(), **PERIOD}),
                       ('/api/statement', {'wallet': address(), **PERIOD, 'selected': []}), ('/api/verify', {})):
        assert client.post(path, json=body).status_code == 503
    release.set()
    first.join()
    assert client.post('/api/verify', json={}).status_code == 422             # the place is free again


def test_leaving_the_page_stops_the_scan(rpc, store, prices, monkeypatch):
    """Uses a real server, because the test client cannot leave halfway."""
    monkeypatch.setattr(statement, 'period', lambda first, last, today=None: REAL_PERIOD(first, last, TODAY))
    wallet = address()
    for n in range(200):
        rpc.pay(wallet, 'USDC', 5_000_000, DAY + n)
    app = create_app(Settings(cache=':memory:', scans_at_once=1, requests_per_minute=1000),
                     Reader([], store, rpc=rpc, per_second=40), prices)
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=0, log_level='critical'))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        wait_for(lambda: server.started)
        port = server.servers[0].sockets[0].getsockname()[1]
        url = f'http://127.0.0.1:{port}/api/scan'
        body = {'wallet': wallet, 'first': '2026-11-01', 'last': '2026-11-30'}
        with requests.post(url, json=body, stream=True, timeout=10) as response:
            lines = response.iter_lines()  # kept, because dropping it closes the connection
            assert b'accounts' in next(lines)
            wait_for(lambda: rpc.reads >= 5)
            assert requests.post(url, json=body, timeout=10).status_code == 503

        def slot_is_free():
            with requests.post(url, json=body, stream=True, timeout=10) as response:
                return response.status_code == 200

        wait_for(slot_is_free)
        assert rpc.reads < 150                                               # it did not read all 200 first
    finally:
        server.should_exit = True
        thread.join(10)


def test_names_labels_and_statements_are_never_saved(client, rpc, store, owner):
    wallet = str(owner.pubkey())
    signature = rpc.pay(wallet, 'USDC', 5_000_000, DAY)
    made = client.post('/api/statement', json={'wallet': wallet, **PERIOD, 'name': 'Private Name', 'selected': [
        {'id': f'{signature}:USDC', 'label': 'Secret Client'}]}).json()
    client.post('/api/verify', json={'payload': made['payload'], 'signature': ''})
    saved = ' '.join(f'{k} {v}' for k, v in store._db.execute('SELECT key, value FROM cache'))
    assert signature in saved and not any(x in saved for x in ('Private Name', 'Secret Client', 'walletslip-statement'))


def test_pages_are_safe_and_give_credit(client):
    for path in ('/', '/verify', '/how'):
        page = client.get(path)
        assert page.status_code == 200 and 'Price data by' in page.text
        assert 'https://www.coingecko.com?utm_source=walletslip' in page.text
        policy = page.headers['content-security-policy']
        assert "script-src 'self';" in policy and 'unsafe' not in policy and "frame-ancestors 'none'" in policy
        assert not re.search(r'<script(?![^>]+src=)|<style|\sstyle=|\son[a-z]+=', page.text)
        for link in re.findall(r'(?:href|src)="(/static/[^"]+)"', page.text):
            assert client.get(link).status_code == 200, link
    assert client.get('/api/options').headers['cache-control'] == 'no-store'
    assert client.get('/docs').status_code == client.get('/openapi.json').status_code == 404


def test_pages_never_turn_text_into_html_or_ask_for_a_transaction():
    code = '\n'.join(p.read_text(encoding='utf-8') for p in STATIC.glob('*.js'))
    for unsafe in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', 'eval(', 'localStorage',
                   'document.cookie', 'signTransaction', 'signAllTransactions', 'signAndSendTransaction'):
        assert unsafe not in code, unsafe


# ------------------------------------------------------------------------------------- settings and scripts
def test_the_key_is_never_sent_to_the_browser(reader, rpc, store, gecko, monkeypatch):
    from walletslip.prices import CoinGecko
    prices = CoinGecko(store, 'very-secret-key', 'pro', gecko, lambda s: None, lambda: NOW)
    client = TestClient(create_app(Settings(cache=':memory:', coingecko_key='very-secret-key',
                                            coingecko_plan='pro'), reader, prices))
    seen = ''.join(client.get(p).text for p in ('/', '/verify', '/how', '/api/options', '/api/rate/ugx', '/healthz'))
    assert 'very-secret-key' not in seen and client.get('/api/options').json()['full_history'] is True


def test_settings_from_the_environment(monkeypatch, tmp_path):
    for name in ('SOLANA_RPC_URLS', 'COINGECKO_API_KEY', 'COINGECKO_API_PLAN', 'WALLETSLIP_TRUST_PROXY'):
        monkeypatch.delenv(name, raising=False)
    assert Settings.from_env().coingecko_plan == 'none' and not Settings.from_env().trust_proxy
    file = tmp_path / '.env'
    file.write_text('# comment\nCOINGECKO_API_KEY="abc"\nSOLANA_RPC_URLS=https://a, https://b\nbroken\n',
                    encoding='utf-8')
    monkeypatch.setenv('SOLANA_RPC_URLS', 'https://already-set')
    monkeypatch.setenv('COINGECKO_API_KEY', '')
    monkeypatch.delenv('COINGECKO_API_KEY')
    web.load_env_file(file)
    loaded = Settings.from_env()
    assert (loaded.coingecko_key, loaded.coingecko_plan, loaded.rpc_urls) == ('abc', 'pro', ['https://already-set'])
    monkeypatch.delenv('COINGECKO_API_KEY')


@pytest.mark.skipif(not shutil.which('node'), reason='needs Node.js')
def test_money_helpers_in_the_browser_keep_every_digit():
    script = f'''
globalThis.document = {{ querySelector: () => null }};
const m = await import({json.dumps((STATIC / 'common.js').as_uri())});
console.log(JSON.stringify([m.group('1234567.50'), m.group('999'), m.group('0.333333'),
  m.group('12345678901234567890.12'),
  m.fromCents(m.cents('90071992547409.93') + m.cents('0.07')), m.fromCents(0n), m.fromCents(5n),
  m.money('1500.00', 'usd'),
  m.when('2026-11-10T09:30:00Z'), m.month('2026-11')]));'''
    run = subprocess.run(['node', '--input-type=module', '-e', script], capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout) == ['1,234,567.50', '999', '0.333333', '12,345,678,901,234,567,890.12',
                                      '90071992547410.00', '0.00', '0.05', '1,500.00 USD', '2026-11-10 09:30 UTC',
                                      'Nov 2026']


@pytest.mark.skipif(not shutil.which('node'), reason='needs Node.js')
def test_the_kes_calculation_on_the_page_matches_the_price_shown():
    """Found by looking at a statement: 150.12 x 129.5 is not the 19,440.99 that was shown."""
    prices = ['150.123456789', '0.9998', '1', '1234.5', '0.00001234567891', '0.9999999', '99.9999995', '0', '250']
    script = f'''
globalThis.document = {{ querySelector: () => null }};
const m = await import({json.dumps((STATIC / 'common.js').as_uri())});
console.log(JSON.stringify({json.dumps(prices)}.map(m.workingPrice)));'''
    run = subprocess.run(['node', '--input-type=module', '-e', script], capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stderr
    shown = json.loads(run.stdout)
    assert shown == ['150.123457', '0.9998', '1', '1,234.5', '0.0000123457', '1', '100', '0', '250']
    for text, price in zip(shown, prices, strict=True):
        worked = Decimal(text.replace(',', '')) * Decimal('155.4706')
        assert abs(worked - Decimal(price) * Decimal('155.4706')) < Decimal('0.0001')


@pytest.mark.skipif(not shutil.which('node'), reason='needs Node.js')
def test_spreadsheet_cells_cannot_run_formulas():
    source = (STATIC / 'app.js').read_text(encoding='utf-8')
    function = re.search(r'export (function csvCell.+?\n}\n)', source, re.S).group(1)
    script = function + ('console.log(JSON.stringify(["=HYPERLINK(1)", "+1", "-1", "@x", "\\tx", "a\\"b", "ok"]'
                         '.map(csvCell)))')
    run = subprocess.run(['node', '-e', script], capture_output=True, text=True, check=False)
    assert json.loads(run.stdout) == ['"\'=HYPERLINK(1)"', '"\'+1"', '"\'-1"', '"\'@x"', '"\'\tx"', '"a""b"', '"ok"']
