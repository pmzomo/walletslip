"""Devnet, Solana's test network: a copy of WalletSlip that reads test money must never be mistaken for the real one."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from walletslip import network, statement
from walletslip.assets import BY_SYMBOL

ROOT = Path(__file__).resolve().parent.parent
# Runs in its own process, because a copy of WalletSlip chooses its network once, when it starts.
DEVNET = """
import json
from datetime import UTC, datetime
from chainkit.constants import CLUSTERS
from fastapi.testclient import TestClient
from solders.keypair import Keypair
from tests.conftest import NOW, FakeGecko, FakeRpc, HOUR, TODAY, fast_reader
from walletslip import assets, network, receipt, signed, statement, web
from walletslip.fx import CentralBank, Valuer
from walletslip.prices import CoinGecko
from walletslip.solana import SolanaError
from walletslip.store import Store
import base64

rpc, store = FakeRpc(), Store()
reader = fast_reader(rpc, store)
try:
    reader.check_network()
    refused = False
except SolanaError as exc:
    refused = 'Solana Devnet' in str(exc)
rpc.genesis = CLUSTERS['devnet']['genesis_hash']
prices = Valuer(CoinGecko(store, '', 'none', FakeGecko(), lambda s: None, lambda: NOW), CentralBank(store))
me, client_wallet = Keypair(), Keypair()
wallet = str(me.pubkey())
tx = rpc.pay(wallet, 'USDC', 5_000_000, NOW - 30 * HOUR, str(client_wallet.pubkey()))
real = rpc.pay_token(wallet, CLUSTERS['mainnet-beta']['usdc_mint'], 9_000_000, NOW - 30 * HOUR)
found = reader.scan(wallet, NOW - 60 * HOUR, NOW)
made = statement.build(reader, prices, wallet=wallet, first='2026-11-01', last='2026-11-30', currency='usd',
                       selected=[{'id': found[0].id, 'label': 'Design work'}], today=TODAY)
made['signature'] = base64.b64encode(bytes(me.sign_message(made['message'].encode()))).decode()
checked = statement.verify(reader, prices, made)
claim = signed.claim_for(reader, tx, to=wallet, asset='USDC', invoice='INV-1', purpose='Design work')
both = {'to': str(me.sign_message(claim['message'].encode())),
        'from': str(client_wallet.sign_message(claim['message'].encode()))}
receipt_checked = signed.check(reader, {'claim': claim['claim'], 'signatures': both})
app = TestClient(web.create_app(web.Settings(cache=':memory:'), reader, prices))
print(json.dumps({
    'refused_mainnet_server': refused, 'assets': {a.symbol: a.mint for a in assets.ASSETS},
    'found': [[p.symbol, p.atomic] for p in found], 'document': made, 'overall': checked['overall'],
    'claim': claim, 'both': both, 'receipt': receipt_checked['overall'],
    'keys': [row[0] for row in store._db.execute("SELECT key FROM cache WHERE key LIKE 'tx:%'")],
    'server': web.Settings().rpc_urls, 'cache': web.Settings().cache, 'not_found': network.NOT_FOUND,
    'pages': {path: app.get(path).text for path in ('/', '/verify', '/how', '/receipt')}}))
"""


def run(value: str, code: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, '-c', code], cwd=ROOT, capture_output=True, text=True, encoding='utf-8',
                          env={**os.environ, 'SOLANA_NETWORK': value, 'PYTHONIOENCODING': 'utf-8'}, timeout=120)


@pytest.fixture(scope='module')
def devnet():
    done = run('devnet', DEVNET)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_devnet_reads_only_test_money(devnet):
    assert devnet['refused_mainnet_server']
    assert set(devnet['assets']) == {'USDC', 'SOL'} and devnet['assets']['USDC'] != BY_SYMBOL['USDC'].mint
    assert devnet['found'] == [['USDC', 5_000_000]]  # mainnet's USDC address means nothing there
    assert devnet['server'] == ['https://api.devnet.solana.com'] and 'Devnet' in devnet['not_found']


def test_devnet_never_shares_saved_transactions_with_mainnet(devnet):
    assert devnet['keys'] and all(key.startswith('tx:devnet:2:') for key in devnet['keys'])
    assert devnet['cache'] == 'var/cache-devnet.sqlite3'


def test_every_step_works_on_devnet_and_says_test_money(devnet):
    assert devnet['overall'] == 'verified' and devnet['receipt'] == 'both'
    assert devnet['document']['payload']['network'] == 'solana-devnet'
    for text in (devnet['document']['message'], devnet['claim']['message']):
        assert 'This is test money with no value.' in text.splitlines()[1]
    for path, html in devnet['pages'].items():
        assert html.count('data-network="devnet"') == 1 and html.count('Solana Devnet: test money.') == 1, path


def test_mainnet_refuses_devnet_documents(devnet, reader, prices, client):
    with pytest.raises(statement.StatementError, match='free test money'):
        statement.verify(reader, prices, devnet['document'])
    answer = client.post('/api/receipt/check', json={'claim': devnet['claim']['claim'],
                                                     'signatures': devnet['both']}).json()
    assert answer['overall'] == 'problem'
    # Even if the payment were on mainnet, the wallets signed a text that says it is test money.
    assert {c['status'] for c in answer['checks']} == {'fail'}


def test_mainnet_is_the_default_and_its_pages_are_unchanged(client: TestClient):
    assert not network.DEVNET and network.NETWORK_ID == 'solana-mainnet' and network.TEST_LINE == []
    for path, name in (('/', 'index'), ('/verify', 'verify'), ('/how', 'how'), ('/receipt', 'receipt')):
        html = (ROOT / f'src/walletslip/static/{name}.html').read_text(encoding='utf-8')
        assert client.get(path).text == html and 'data-network' not in html


def test_an_unknown_network_stops_at_the_start():
    done = run('testnet', 'import walletslip.web')
    assert done.returncode != 0 and 'SOLANA_NETWORK must be' in done.stderr


# ------------------------------------------------------------------------------------- one address, two copies
PAGES = """
import json
from pathlib import Path
from walletslip import network
static = Path(network.__file__).parent / 'static'
print(json.dumps({name: network.page((static / name).read_text(encoding='utf-8'))
                  for name in ('index.html', 'receipt.html', 'verify.html', 'how.html')}))
"""


def pages_with(env):
    run = subprocess.run([sys.executable, '-c', PAGES], cwd=ROOT, capture_output=True, text=True,
                         env={**os.environ, 'PYTHONPATH': str(ROOT / 'src'), **env})
    return run


def test_a_devnet_copy_in_a_folder_points_every_link_into_its_folder():
    run = pages_with({'SOLANA_NETWORK': 'devnet', 'WALLETSLIP_BASE': '/devnet', 'WALLETSLIP_SWITCH': '/,/devnet/'})
    assert run.returncode == 0, run.stderr
    for name, html in json.loads(run.stdout).items():
        links = [part.split('"')[0] for part in html.split('href="/')[1:] + html.split('src="/')[1:]]
        assert links and all(link.startswith('devnet/') for link in links if link not in ('', 'devnet/')), (name, links)
        assert 'data-base="/devnet"' in html and 'data-network="devnet"' in html and network.BANNER in html
        assert '<a href="/devnet/" data-choose="devnet" aria-current="true">' in html
        assert '<a href="/" data-choose="mainnet">Mainnet</a>' in html
        assert '<script type="module" src="/devnet/static/choose.js">' in html


def test_the_mainnet_copy_shows_the_switch_and_stays_at_the_top():
    run = pages_with({'SOLANA_NETWORK': '', 'WALLETSLIP_BASE': '', 'WALLETSLIP_SWITCH': '/,/devnet/'})
    assert run.returncode == 0, run.stderr
    for html in json.loads(run.stdout).values():
        assert 'data-base' not in html and 'data-network' not in html and network.BANNER not in html
        assert '<a href="/" data-choose="mainnet" aria-current="true">Mainnet</a>' in html
        assert 'href="/devnet/static' not in html and 'data-devnet-home="/devnet/"' in html


def test_without_a_switch_a_mainnet_page_is_unchanged():
    run = pages_with({'SOLANA_NETWORK': '', 'WALLETSLIP_BASE': '', 'WALLETSLIP_SWITCH': ''})
    pages = json.loads(run.stdout)
    static = ROOT / 'src' / 'walletslip' / 'static'
    assert all(html == (static / name).read_text(encoding='utf-8') for name, html in pages.items())


@pytest.mark.parametrize('env', [{'WALLETSLIP_BASE': 'devnet'}, {'WALLETSLIP_BASE': '/dev net'},
                                 {'WALLETSLIP_SWITCH': '/devnet/'}, {'WALLETSLIP_SWITCH': 'https://x/,/devnet/'}])
def test_a_wrong_folder_or_switch_stops_the_app(env):
    assert pages_with(env).returncode != 0
