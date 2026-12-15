# WalletSlip

**Turn the crypto payments in your Solana wallet into an income statement that anyone can check.**

Try it: **https://wslip.sayaricyber.co.ke**

People paid in crypto often need to show what they earned: to rent a home, get a loan or do their accounts. A wallet
history does not show what each payment was worth when it arrived, and a screenshot is easy to fake.

WalletSlip:

1. **Finds** the SOL, USDC, USDT, PYUSD, USDG and EURC that arrived in a wallet.
2. **Values** each payment at the CoinGecko price closest to when it arrived. If there is no price within 90 minutes, it
   says "not priced". It never assumes a stablecoin is worth exactly 1.
3. **Separates** likely payments from swaps, refunds, tiny amounts and transfers between your own wallets. You decide
   what counts as income.
4. **Creates** a statement that your wallet must sign. The PDF, the file and the spreadsheet unlock only after it is
   signed, so every copy shows the statement is yours. Signing is free, is not a transaction and cannot move money.
5. **Checks** a statement again from the start. Anyone can do this without an account, with one click on the link in
   the PDF, or with the file.
6. **Makes a receipt** for any single Solana transaction: what moved, what it was worth when it happened and today, the
   network fee, and links to the transaction on Solana Explorer and Solscan. Paste a transaction link from your wallet
   app and share the receipt's link. It is read again from Solana and CoinGecko every time it is opened, so it cannot
   be edited. A receipt for a payment must first be signed by the receiver or the payer: its link, QR code and PDF
   unlock only after that, so the other side gets a link they can check and sign too. A swap has no other side, so its
   receipt is shared straight away.
7. **Lets both sides sign what a payment was for.** On a receipt for a payment, add the invoice number and what it was
   for, and sign them with your wallet. The payer can countersign the same details. Anyone with the link sees three
   checks: the payment matches Solana exactly, the receiver's signature matches, and the payer's signature matches. The
   receipt has a QR code with the whole link, and your income statement can carry it, so the statement shows what each
   payment was for and who signed. While choosing your income, "Create signed receipt" on a payment does all of it in
   place: you sign, the receipt is checked and attached, and the payer can countersign on the same device or from a
   link you send them. Nothing is saved: the details travel in the link.
8. **Requires a wallet signature before anything leaves the page.** A statement's PDF, file and spreadsheet unlock only
   after its wallet signs it, and a payment's receipt can be shared, saved or printed only after the receiver or the
   payer signs it. So every copy that leaves WalletSlip carries a signature anyone can check, and that signature is the
   proof that the document belongs to the wallet's owner. The same rule applies on mainnet and on Devnet.

## Screenshots

All pictures are from the live app. It reads Solana mainnet, and its Devnet copy at
[/devnet/](https://wslip.sayaricyber.co.ke/devnet/) uses free test money (see
[Try it with test money](#try-it-with-test-money)). The last three come from the Devnet copy: the yellow bar says so,
and the coins have no value. Prices are CoinGecko's real prices.

**Real payments or free test money:** the first visit asks which to use, and the switch at the top of every page changes
it at any time

![WalletSlip asks which money to use: real payments on Solana mainnet, or free test money on Solana Devnet](docs/screenshots/walletslip-choose.png)

**Choose your income:** each payment valued at the CoinGecko price closest to when it arrived (test money)

![A 5 USDC test payment valued at 5.00 USD, with the time of the price used](docs/screenshots/walletslip-income.png)

**A receipt for one transaction:** what moved, what it was worth then and today, the network fee, and how it was valued
(test money)

![A receipt for 5 test USDC, read from Solana Devnet and valued with CoinGecko prices](docs/screenshots/walletslip-receipt.png)

**Both sides sign what a payment was for** (test money)

![The form to add an invoice number and what the payment was for, then sign it with a wallet](docs/screenshots/walletslip-sign.png)

## Run it

You need Python 3.11 or newer. **You do not need an API key to try it.**

```bash
git clone <this repository>
cd walletslip
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -e .
walletslip
```

Open http://127.0.0.1:8020.

With no key, CoinGecko prices go back 365 days, and it limits how fast we can ask for them. For older payments and faster
results, copy `.env.example` to `.env`, add your CoinGecko API key, then restart. If it is a free Demo key, also set
`COINGECKO_API_PLAN=demo`. WalletSlip only uses the key on the server and never sends it to the browser. Git ignores
`.env`.

The default Solana server is public and free, so it is slow. WalletSlip makes about 3 calls a second to stay within its
limit, so 100 transactions take about 35 seconds. For a busy website, use your own server (see `.env.example`).

## How CoinGecko API is used

Every value in a statement comes from CoinGecko. Without it, WalletSlip could only list token amounts.

| What we need | Endpoint | How we use it |
|---|---|---|
| The price when a payment arrived | `/coins/{id}/market_chart/range` | We ask for 30 days at a time (plus 2 hours at each end), because ranges of 2 to 90 days usually have **hourly** prices. Then we use the recorded price closest to the payment. One answer can price many payments, so we save it. |
| Today's price | `/simple/price` | To compare the value then with the value now: on a statement as a reference, and on a receipt as "worth today" and how much the price changed. It is never part of a statement. |
| Any token on a receipt | `/coins/solana/contract/{address}` | Finds CoinGecko's coin for a token's exact address, so a receipt can name and price any token CoinGecko lists. A token it does not list is shown by its address, never by the name it gives itself. |
| Today's rate for currencies such as the Ugandan shilling | `/exchange_rates` | Only as a reference, and always labelled as today's rate. We do not have past rates for these, so they are never used to value a payment. |

- **Prices are never guessed.** We do not average prices or fill gaps. Each price is shown with its time.
- **Every digit is kept.** We request full precision and use decimal numbers, not floating point. Screens may round a
  price to make it easier to read.
- **Stablecoins use their real price.** When one is valued in its own currency, we say so if its price was at least 1%
  away from 1. For example, CoinGecko's USDC price at 07:00 UTC on 11 March 2023 was about $0.90. WalletSlip would value
  1,000 USDC that arrived at 07:20 at about $901, not $1,000. Dates this old need a CoinGecko key with full price history.
- **It handles problems.** It slows down for CoinGecko's limits, and tries again if CoinGecko is busy. It tells you if a
  date is not in your plan or if CoinGecko refuses the key.

### Kenyan shillings (KES)

CoinGecko does not have price history in KES, so we use two sources:

> KES price = CoinGecko's US dollar price when the payment arrived x the **Central Bank of Kenya (CBK) rate for that day**

- Each payment shows the dollar price, the rate and the rate's date. All three are in the signed statement, and the Check
  page looks them up again.
- The day is the day in Nairobi. For weekends and holidays, we use the last rate before that day, up to 7 days earlier.
  We only do this once a later rate exists. Until then, that day's rate could still be on its way, so we say "not
  priced". This means the same statement gets the same rate when it is checked later.
- CBK's rates come from [Frankfurter](https://frankfurter.dev), which is free and needs no key. We only use its CBK data,
  because its usual KES rate mixes several sources. Saved rates are reused, and Frankfurter only sees the dates we need.
- On 2 December 2026, we compared Frankfurter with CBK's own file. **All 998 rates from 1 January 2020 to 3 January 2024
  matched.** CBK's file listed two rates for 2 of those days, and Frankfurter used one of them. The file ends there.
- These are CBK's indicative rates. A bank or M-Pesa may give you a different rate.

Pages and statements with CoinGecko data say "Price data by CoinGecko", with a link. Spreadsheets list the
price source. KES values also say where the exchange rates come from.

## How Solana is used

WalletSlip reads **Solana mainnet**. Payments are read with
[chainkit](https://github.com/pmzomo/chainkit), an open source Solana library that Peter Nzomo also wrote.
It was published separately before this project. WalletSlip's own code adds SOL, Token-2022 and the rest of the app.

- **It only uses finalized transactions**, in the legacy, version 0 and version 1 formats.
- **It checks the wallet's token accounts.** This includes extra accounts, and the usual account for each supported token
  even if it was closed.
- **It looks at balance changes**, so it does not matter which app or program sent the money.
- **It matches exact token addresses.** Fake tokens are not counted. Classic tokens and Token-2022 are both supported.
- **It never hides a transaction it could not read.** If Solana lists one that we cannot read, the whole scan stops.
- **Your wallet signs a message, not a transaction.** The message includes the statement's SHA-256 fingerprint, so any
  change to the statement breaks the signature.
- **Receipts read one transaction by its ID**, finalized and from mainnet only. What moved comes from each owner's
  balance changes: tokens over all of their token accounts, and SOL including wrapped SOL. The network fee is shown on
  its own, with who paid it. The SOL that keeps a new token account open is a deposit: when one wallet pays it for
  another, the receipt says so, and never counts it as a payment.
- **Signed receipts are checked against Solana.** The details name the transaction, the payer, the receiver, the token
  and the exact amount. A receipt is only for a payment from one other wallet that the receiver did not sign, read the
  same way as a statement's payments. Wallets sign the details' text (Ed25519 over its UTF-8 bytes, in base58), which
  anyone can check without WalletSlip. See [How it works](https://wslip.sayaricyber.co.ke/how#signed).

## How checking works

The Check page does not trust anything in the file. It runs five checks:

| Check | What it does |
|---|---|
| Wallet approval | Checks that the wallet signed this exact statement |
| Payments on Solana | Reads every amount, time and sender again |
| Kind of payment | Looks for swaps, and for transactions the wallet signed itself |
| Values | Looks up every price again. For KES, it also checks CBK's rate and its date, which must match. For prices and rates, a difference of up to 1% is allowed, because old figures can be corrected |
| Totals | Adds everything up again |

**One click to check.** Once a statement is signed, its PDF has a link to the Check page. The link carries the whole
signed statement after the "#", compressed, so the person checking it does not need the file. Browsers never send the
part after "#" to a server. The Check page sends the statement to be checked, exactly as it does with a file, and
nothing is saved. A statement too long for a link (over 60,000 characters packed) is checked with its file. A printed
copy cannot be clicked.

When payments carry signed receipts, a sixth check, **Signed receipts**, checks every signature in them again, and
that each receipt names the payment's sender as its payer.

The result is **Verified** only if all the checks are completed and pass. If any check fails, it says **Do not rely on
this statement**. If nothing fails but something could not be checked, it says **Not verified**. A network problem can
never lead to "Verified". The wallet's owner is the person most likely to cheat, so our tests include false statements
with a **valid signature**.

### What it cannot prove

- Who the owner or senders are, or why someone was paid. Names and labels are typed by the owner. A signed receipt shows
  that the wallets that signed it approved what a payment was for, not who owns those wallets or that anything was
  delivered.
- That there is no other income. Someone can also send money to themselves from a wallet they did not list.
- Whether the owner paid a sender back, or owns the sending wallet. When WalletSlip first finds payments, it warns about
  senders the wallet also paid in that period, and about wallets the owner listed. It cannot do this when it checks a
  statement. That is why the Check page shows who sent the money.
- That the person who sent the file owns the wallet. If it matters, ask them to make a new statement while you watch.

A statement also shows the owner's wallet address, so it should only be shared with people they trust. WalletSlip is not
tax, legal or financial advice.

## Privacy and safety

- There are no accounts, cookies or trackers. Names, labels and statements are never saved. We only save public
  transactions and prices. Saved transactions do show which wallets took part.
- WalletSlip never asks for a secret phrase, and never asks a wallet to sign or send a transaction.
- The check link holds the whole statement, including the wallet address, so share it like the file.
- A receipt's link holds the transaction ID. The wallet and currency you chose go after the "#", which browsers do not
  send when they open a page, and the page then asks for the receipt with them in the body of the request. Receipts are
  never saved: each one is read again when its link is opened.
- Like any web server, ours logs each request (the IP address, the time and the page) and keeps those logs for 14 days. A wallet address is never part of a logged address: wallets travel in
  the body of requests, which is not logged. A receipt page's address holds its transaction ID, so that is logged.
- A signed receipt's details (invoice number, what it was for, signatures) also go after the "#". To check them, the
  page sends them once, and they are never saved. Its QR code is drawn in the browser, so the details never reach a
  server for that either.
- On a phone, a wallet can only sign inside its own app's browser. If none is found, WalletSlip offers links that open it
  in [Phantom](https://docs.phantom.com/phantom-deeplinks/other-methods/browse) or
  [Solflare](https://docs.solflare.com/solflare/technical/deeplinks/other-methods/browse) before you start. Such a link
  gives Phantom or Solflare the page's whole address, including the part after the "#", so that it can open it.
- The pages only load their own scripts and styles. Text from a file is never turned into HTML. Spreadsheet cells cannot
  run as formulas.
- There are limits on file size, requests from each visitor, and large jobs running at once. If someone leaves during a
  scan, it stops.

If you put it online, use HTTPS and one server process. A check of 200 payments can take over a minute, so set your
proxy's read timeout to at least 5 minutes. Check the settings in `.env.example` first.

## Limits

- Up to 366 days and 600 transactions in a scan, and 200 payments in a statement. Very busy wallets, such as exchanges,
  will not work.
- Prices are usually hourly, so they can differ from the exact price when a payment arrived. The time is always shown.
- It may not find payments to an extra token account (not the usual one) that has since been closed. They are only found
  if the wallet itself was part of the transaction.
- Statements do not support other tokens, staking rewards paid to a stake account, or compressed tokens. Receipts show
  any token, but only price the ones CoinGecko lists.
- A receipt values a transaction at CoinGecko's hourly price, so for a swap its "you got less than you gave" is rough.
  For a swap's exact cost, use [Swaplytics](https://swaply.sayaricyber.co.ke).
- A SOL payment split between several senders may show "sender unknown".
- Up to 200 signed receipt links can be pasted at once, one for each payment a statement can have. Each receipt is
  checked within a minute and a whole paste within 3 minutes. A receipt that could not be checked in time says so, and
  the statement waits until it is pasted again.

## APIs and libraries used

- [CoinGecko API](https://www.coingecko.com/en/api): prices for every payment, then and today.
- [Frankfurter](https://frankfurter.dev): the Central Bank of Kenya's exchange rates, for KES.
- [chainkit](https://github.com/pmzomo/chainkit) (`solana-chainkit` on PyPI): our own open source Solana library,
  developed and published separately (0.1.0 on 25 November 2026). Used here for
  reading payments from Solana.
- [solders](https://github.com/kevinheavey/solders), [FastAPI](https://fastapi.tiangolo.com),
  [Requests](https://requests.readthedocs.io) and [Uvicorn](https://www.uvicorn.org).

## Try it with test money

You can try every step, including paying and signing, without spending anything. Devnet is Solana's public test network,
and its coins are free and worth nothing. On the live app, choose **Free test money** when it asks, or use the
Mainnet / Devnet switch at the top of any page. The Devnet copy is at https://wslip.sayaricyber.co.ke/devnet/.

To run a Devnet copy yourself, stop WalletSlip, then start it with `SOLANA_NETWORK` set:

```sh
SOLANA_NETWORK=devnet PORT=8021 .venv/bin/walletslip          # macOS or Linux
```

```powershell
$env:SOLANA_NETWORK = "devnet"; $env:PORT = "8021"; .venv\Scripts\walletslip    # Windows PowerShell
```

Use two accounts in a wallet app with its test network turned on. Get free test SOL from https://faucet.solana.com and
free test USDC from https://faucet.circle.com for the first account, then pay the second one.

A Devnet copy counts test USDC and test SOL only, and values them at CoinGecko's real prices to show how it works. It
says "test money" on every page, in every printed statement and in every message it asks a wallet to sign. The normal app
refuses its statements and receipts.

The live app runs both copies at one address. The Devnet copy is started with `WALLETSLIP_BASE=/devnet`, so every link
and request on its pages starts with that folder, and the web server sends `/devnet/` to it. Both copies are started with
`WALLETSLIP_SWITCH=/,/devnet/`, which adds the switch at the top of each page and, on the main page, asks once per visit
which money to use.

## Tests

```bash
pip install -e ".[dev]"
ruff check .
pytest                                            # also runs tests/js with Node, if Node is installed
WALLETSLIP_LIVE=1 pytest tests/test_live.py -v    # uses real Solana and CoinGecko data
```

In PowerShell, run `$env:WALLETSLIP_LIVE = "1"` first, then `pytest tests/test_live.py -v`. The live tests only read data.
Without an API key, they can take several minutes.

| File | What it does |
|---|---|
| `src/walletslip/solana.py` | Finds payments and decides what kind each one is |
| `src/walletslip/prices.py` | Finds CoinGecko prices |
| `src/walletslip/fx.py` | Finds Central Bank of Kenya rates and works out KES prices |
| `src/walletslip/statement.py` | Makes and checks statements |
| `src/walletslip/receipt.py` | Makes a receipt for one transaction |
| `src/walletslip/signed.py` | Builds the text that both sides sign, and checks signed receipts against Solana |
| `src/walletslip/static/qr.js` | Draws QR codes in the browser. Tested module for module against the python qrcode library |
| `src/walletslip/web.py` | Runs the website and API |
| `src/walletslip/static/` | Contains the pages. There is no build step |
| `src/walletslip/static/link.js` | Packs a signed statement into a check link, and safely unpacks one |

WalletSlip is not connected
to or endorsed by CoinGecko or the Solana Foundation.

Copyright 2026 Peter Nzomo. Licence: [Apache 2.0](LICENSE). See also [NOTICE](NOTICE).
