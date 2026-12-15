"""The web app. It keeps no accounts, names, labels or statements: only a cache of public transactions and prices."""
import asyncio
import json
import os
import queue
import threading
import time
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StringConstraints
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException

from . import __version__, receipt, signed, statement
from .assets import ASSETS, BY_SYMBOL, CURRENCIES, DUST, TODAY_ONLY
from .fx import CentralBank, Valuer
from .network import DEVNET, SERVER
from .network import page as for_network
from .prices import MAX_GAP, CoinGecko, PriceServiceBusy, PriceUnavailable
from .solana import MAX_TRANSACTIONS, PAYMENT, PUBLIC_SPEED, Reader, SolanaError, clean_address
from .store import Store

STATIC = Path(__file__).parent / 'static'
MAX_BODY = 1_000_000
CACHE = 'var/cache-devnet.sqlite3' if DEVNET else 'var/cache.sqlite3'
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "frame-ancestors 'none'; form-action 'self'; base-uri 'none'; object-src 'none'")
SECURITY = {'Content-Security-Policy': CSP, 'X-Content-Type-Options': 'nosniff', 'X-Frame-Options': 'DENY',
            'Referrer-Policy': 'no-referrer',
            'Permissions-Policy': 'camera=(), microphone=(), geolocation=()'}
Short = Annotated[str, StringConstraints(max_length=100)]


@dataclass
class Settings:
    rpc_urls: list[str] = field(default_factory=lambda: [SERVER])
    coingecko_key: str = ''
    coingecko_plan: str = 'none'
    rpc_speed: float = PUBLIC_SPEED
    cache: str = CACHE
    requests_per_minute: int = 30
    scans_at_once: int = 3
    trust_proxy: bool = False  # only when a proxy you control sets X-Real-IP

    @classmethod
    def from_env(cls) -> 'Settings':
        env = os.environ
        key = env.get('COINGECKO_API_KEY', '').strip()
        return cls(rpc_urls=[u.strip() for u in env.get('SOLANA_RPC_URLS', '').split(',') if u.strip()]
                   or cls().rpc_urls,
                   coingecko_key=key,
                   coingecko_plan=env.get('COINGECKO_API_PLAN', '').strip().lower() or ('pro' if key else 'none'),
                   rpc_speed=float(env.get('SOLANA_CALLS_PER_SECOND') or PUBLIC_SPEED),
                   cache=env.get('WALLETSLIP_CACHE', CACHE),
                   requests_per_minute=int(env.get('WALLETSLIP_REQUESTS_PER_MINUTE', '30')),
                   scans_at_once=int(env.get('WALLETSLIP_SCANS_AT_ONCE', '3')),
                   trust_proxy=env.get('WALLETSLIP_TRUST_PROXY', '').lower() in {'1', 'true', 'yes'})


def load_env_file(path: Path = Path('.env')) -> None:
    if path.exists():
        for line in path.read_text(encoding='utf-8').splitlines():
            key, sign, value = line.strip().partition('=')
            if sign and key and not key.startswith('#'):
                os.environ.setdefault(key.strip(), value.strip().strip('"\''))


class ScanIn(BaseModel):
    wallet: Short
    first: Short
    last: Short
    currency: Short = 'usd'
    own_wallets: list[Short] = Field(default_factory=list, max_length=5)


class SelectedIn(BaseModel):
    id: Annotated[str, StringConstraints(max_length=120)]
    label: Annotated[str, StringConstraints(max_length=200)] = ''
    receipt: dict[str, Any] | None = None  # a signed receipt for this payment, checked by signed.for_statement


class ReceiptIn(BaseModel):
    """A receipt asked for in the body of the request, not its address: web servers log addresses, so a wallet address
    there would end up in the logs."""
    signature: Short
    wallet: Short = ''
    currency: Short = 'usd'


class ClaimIn(BaseModel):
    signature: Short
    to: Short
    asset: Short
    invoice: Annotated[str, StringConstraints(max_length=200)] = ''
    purpose: Annotated[str, StringConstraints(max_length=400)] = ''


class StatementIn(BaseModel):
    wallet: Short
    first: Short
    last: Short
    currency: Short = 'usd'
    name: Annotated[str, StringConstraints(max_length=200)] = ''
    selected: list[SelectedIn] = Field(max_length=statement.MAX_PAYMENTS)


class Limiter:
    """A simple limit for each address, kept in memory (run one server process)."""

    def __init__(self, per_minute: int):
        self.per_minute, self._hits, self._lock = per_minute, defaultdict(deque), threading.Lock()

    def allow(self, who: str) -> bool:
        now = time.monotonic()
        with self._lock:
            if len(self._hits) > 10_000:
                self._hits = defaultdict(deque, {k: v for k, v in self._hits.items() if v and v[-1] > now - 60})
            hits = self._hits[who]
            while hits and hits[0] <= now - 60:
                hits.popleft()
            if len(hits) >= self.per_minute:
                return False
            hits.append(now)
            return True


class BodyLimit:
    """Stop reading a request once it is too big, even if it does not say how big it is."""

    def __init__(self, app: Any):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        if scope['method'] not in {'POST', 'PUT', 'PATCH'}:
            return await self.app(scope, receive, send)
        chunks, size, more = [], 0, True
        while more:
            part = await receive()
            if part['type'] == 'http.disconnect':
                return None
            chunks.append(part.get('body', b''))
            size += len(chunks[-1])
            more = part.get('more_body', False)
            if size > MAX_BODY:
                return await JSONResponse({'error': 'That file is too big.'}, 413)(scope, receive, send)
        sent = False

        async def replay():
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {'type': 'http.request', 'body': b''.join(chunks), 'more_body': False}
        return await self.app(scope, replay, send)


class Guard:
    """Limits each visitor and adds security headers. It passes messages straight through, so a scan is told at once
    when its visitor leaves."""

    def __init__(self, app: Any, limiter: Limiter, trust_proxy: bool):
        self.app, self.limiter, self.trust_proxy = app, limiter, trust_proxy

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)

        async def secure(message):
            if message['type'] == 'http.response.start':
                headers = MutableHeaders(scope=message)
                headers.update(SECURITY)
                if scope['path'].startswith('/api/'):
                    headers['Cache-Control'] = 'no-store'
                elif scope['path'].startswith('/static/'):
                    headers['Cache-Control'] = 'no-cache'  # pages and scripts must always match
            await send(message)

        if scope['method'] == 'POST' or scope['path'].startswith('/api/receipt/'):
            who = scope['client'][0] if scope.get('client') else 'unknown'
            if self.trust_proxy:
                who = Headers(scope=scope).get('x-real-ip', who)
            if not self.limiter.allow(who):
                return await JSONResponse({'error': 'Too many requests. Please wait a minute.'}, 429)(
                    scope, receive, secure)
        return await self.app(scope, receive, secure)


class ScanResponse(StreamingResponse):
    """Whatever happens to the connection, `stopped` is set at the end, so the scan never keeps running alone."""

    def __init__(self, content: Any, stopped: threading.Event, **options: Any):
        super().__init__(content, **options)
        self.stopped = stopped

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.stopped.set()


def priced(prices: Valuer, payment, currency: str) -> dict[str, Any]:
    """One line of the review list. If there is no trustworthy price, it says why and gives no value."""
    asset = BY_SYMBOL[payment.symbol]
    row = {'id': payment.id, 'signature': payment.signature, 'asset': asset.symbol,
           'amount': statement.plain(asset.amount(payment.atomic)), 'received_at': statement.iso(payment.received_at),
           'senders': list(payment.senders), 'kind': payment.kind, 'reason': statement.REASONS[payment.kind],
           'price': None, 'value': None, 'price_at': None, 'price_gap_minutes': None, 'price_problem': '', 'note': '',
           'usd_price': None, 'rate': None, 'rate_day': None}
    try:
        point = prices.price_at(asset.coin_id, currency, payment.received_at)
    except PriceUnavailable as exc:
        row['price_problem'] = str(exc)
    else:
        value = statement.value_of(asset, payment.atomic, point)
        row.update(price=statement.plain(point.price), value=str(value), price_at=statement.iso(point.at),
                   price_gap_minutes=round(point.gap / 60), note=statement.note_for(asset, currency, point))
        if point.usd_price is not None and point.rate is not None:
            row.update(usd_price=statement.plain(point.usd_price), rate=statement.plain(point.rate),
                       rate_day=point.rate_day)
        if payment.kind == PAYMENT and value < DUST[currency]:
            row['reason'] = 'This is a tiny amount. Scammers often send these.'
    row['suggested'] = payment.kind == PAYMENT and row['value'] is not None and not row['reason']
    return row


def worth_today(prices: Valuer, rows: list[dict[str, Any]], currency: str) -> dict[str, str]:
    """Today's price of each asset, for comparison. Missing prices are left out."""
    symbols = {row['asset'] for row in rows}
    try:
        now = prices.current([BY_SYMBOL[s].coin_id for s in symbols], currency)
    except PriceUnavailable:
        return {}
    return {s: statement.plain(now[BY_SYMBOL[s].coin_id]) for s in symbols if BY_SYMBOL[s].coin_id in now}


def create_app(settings: Settings | None = None, reader: Reader | None = None,
               prices: Valuer | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    store = Store(settings.cache)
    reader = reader or Reader(settings.rpc_urls, store, per_second=settings.rpc_speed)
    prices = prices or Valuer(CoinGecko(store, settings.coingecko_key, settings.coingecko_plan), CentralBank(store))
    limiter, slots = Limiter(settings.requests_per_minute), threading.BoundedSemaphore(settings.scans_at_once)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        store.prune()
        yield

    app = FastAPI(title='WalletSlip', version=__version__, docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    app.add_middleware(BodyLimit)
    app.add_middleware(Guard, limiter=limiter, trust_proxy=settings.trust_proxy)  # added last, so it runs first

    @app.exception_handler(SolanaError)
    @app.exception_handler(statement.StatementError)
    @app.exception_handler(receipt.ReceiptError)
    @app.exception_handler(signed.SignedError)
    @app.exception_handler(PriceUnavailable)
    async def friendly(_request: Request, exc: Exception):
        return JSONResponse({'error': str(exc)}, 503 if isinstance(exc, PriceServiceBusy) else 422)

    @app.exception_handler(RequestValidationError)
    async def invalid(_request: Request, _exc: RequestValidationError):
        return JSONResponse({'error': 'Some of the details are missing or too long.'}, 422)

    @app.exception_handler(HTTPException)  # such as a missing page, or JSON that is too deeply nested to read
    async def refused(_request: Request, exc: HTTPException):
        text = 'This page does not exist.' if exc.status_code == 404 else 'We could not read this request.'
        return JSONResponse({'error': text}, exc.status_code, headers=exc.headers)

    def busy() -> JSONResponse:
        return JSONResponse({'error': 'WalletSlip is busy. Please try again in a minute.'}, 503)

    # --------------------------------------------------------------------------------- API
    @app.get('/healthz')
    def healthz():
        return {'ok': True}

    @app.get('/api/options')
    def options():
        return {'assets': [{'symbol': a.symbol, 'name': a.name} for a in ASSETS], 'currencies': CURRENCIES,
                'today_only': TODAY_ONLY, 'max_transactions': MAX_TRANSACTIONS, 'max_days': statement.MAX_DAYS,
                'max_payments': statement.MAX_PAYMENTS, 'max_gap_minutes': MAX_GAP // 60,
                'full_history': settings.coingecko_plan == 'pro'}

    @app.get('/api/rate/{code}')
    def rate(code: str):
        # Today's rate, for the total shown "for reference": any currency WalletSlip knows except the dollar itself.
        if code not in TODAY_ONLY and (code not in CURRENCIES or code == 'usd'):
            raise statement.StatementError('Choose a currency from the list.')
        return {'code': code, 'per_usd': statement.plain(round(prices.usd_rate_today(code), 4))}

    @app.post('/api/scan')
    def scan(body: ScanIn):
        wallet = clean_address(body.wallet)
        own = frozenset(clean_address(w) for w in body.own_wallets if w.strip()) - {wallet}
        start, end = statement.period(body.first, body.last)
        if body.currency not in CURRENCIES:
            raise statement.StatementError('Choose a currency from the list.')
        if not slots.acquire(blocking=False):
            return busy()
        events: queue.Queue[dict[str, Any] | None] = queue.Queue()
        stopped = threading.Event()

        def progress(step: str, done: int, total: int) -> None:
            if stopped.is_set():
                raise SolanaError('stopped')
            events.put({'step': step, 'done': done, 'total': total})

        def work() -> None:
            try:
                found = reader.scan(wallet, start, end, own, progress)
                rows = []
                for count, payment in enumerate(found, 1):
                    progress('prices', count, len(found))
                    rows.append(priced(prices, payment, body.currency))
                events.put({'result': {'wallet': wallet, 'first': body.first, 'last': body.last,
                                       'currency': body.currency, 'payments': rows,
                                       'today': worth_today(prices, rows, body.currency)}})
            except (SolanaError, statement.StatementError, PriceUnavailable) as exc:
                events.put({'error': str(exc)})
            except Exception:  # never show internal details, and never leave the browser waiting
                events.put({'error': 'Something went wrong on our side. Nothing was saved. Please try again.'})
                raise
            finally:
                slots.release()
                events.put(None)

        try:
            threading.Thread(target=work, daemon=True).start()
        except RuntimeError:  # pragma: no cover - the computer has run out of threads
            slots.release()
            return busy()

        async def stream() -> AsyncIterator[str]:
            while True:  # waiting without blocking a thread, so leaving the page can interrupt it
                try:
                    event = events.get_nowait()
                except queue.Empty:
                    await asyncio.sleep(0.05)
                    continue
                if event is None:
                    return
                yield json.dumps(event, ensure_ascii=False) + '\n'
        return ScanResponse(stream(), stopped, media_type='application/x-ndjson', headers={'X-Accel-Buffering': 'no'})

    @app.post('/api/statement')
    def make(body: StatementIn):
        if not slots.acquire(blocking=False):
            return busy()
        try:
            return statement.build(reader, prices, wallet=body.wallet, first=body.first, last=body.last,
                                   currency=body.currency, name=body.name,
                                   selected=[item.model_dump(exclude_none=True) for item in body.selected])
        finally:
            slots.release()

    def receipt_for(signature: str, wallet: str, currency: str):
        if len(signature) > 100:
            raise receipt.ReceiptError('That is not a Solana transaction ID or link.')
        if not slots.acquire(blocking=False):
            return busy()
        try:
            return receipt.build(reader, prices, signature, wallet=wallet.strip(), currency=currency)
        finally:
            slots.release()

    @app.post('/api/receipt')
    def make_receipt(body: ReceiptIn):
        """What the receipt page asks for: the wallet stays out of the address, so out of the web server's logs."""
        return receipt_for(body.signature, body.wallet, body.currency)

    @app.get('/api/receipt/{signature}')
    def make_receipt_by_address(signature: str, wallet: Short = '', currency: Short = 'usd'):
        """The same, for links and tools made before the POST. A wallet given here is in the address, so in the logs."""
        return receipt_for(signature, wallet, currency)

    @app.post('/api/receipt/claim')
    def receipt_claim(body: ClaimIn):
        """The details to sign for one payment, and the exact text the wallet will show."""
        if not slots.acquire(blocking=False):
            return busy()
        try:
            return signed.claim_for(reader, body.signature, to=body.to, asset=body.asset, invoice=body.invoice,
                                    purpose=body.purpose)
        finally:
            slots.release()

    @app.post('/api/receipt/check')
    def receipt_check(document: dict[str, Any]):
        """Check a signed receipt from its link. Nothing in it is saved."""
        if not slots.acquire(blocking=False):
            return busy()
        try:
            return signed.check(reader, document)
        finally:
            slots.release()

    @app.post('/api/verify')
    def check(document: dict[str, Any]):
        if not slots.acquire(blocking=False):
            return busy()
        try:
            return statement.verify(reader, prices, document)
        finally:
            slots.release()

    # --------------------------------------------------------------------------------- pages
    def page(name: str):
        html = for_network((STATIC / name).read_text(encoding='utf-8'))
        return lambda: HTMLResponse(html, headers={'Cache-Control': 'no-cache'})

    app.get('/', include_in_schema=False)(page('index.html'))
    app.get('/verify', include_in_schema=False)(page('verify.html'))
    app.get('/how', include_in_schema=False)(page('how.html'))
    app.get('/receipt', include_in_schema=False)(page('receipt.html'))
    app.get('/receipt/{signature}', include_in_schema=False)(lambda signature: page('receipt.html')())
    app.mount('/static', StaticFiles(directory=STATIC), name='static')
    return app


def main() -> None:
    import uvicorn
    load_env_file()
    uvicorn.run(create_app(), host=os.environ.get('HOST', '127.0.0.1'), port=int(os.environ.get('PORT', '8020')),
                proxy_headers=False, server_header=False)


if __name__ == '__main__':
    main()
