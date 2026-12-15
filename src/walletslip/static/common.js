// Helpers shared by every page. All text is added with textContent, so nothing from a file or wallet can become HTML.

export const $ = (selector) => document.querySelector(selector);

export function h(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (key === 'class') node.className = value;
    else if (key in node && typeof value === 'boolean') node[key] = value;
    else node.setAttribute(key, value === true ? '' : value);
  }
  node.append(...children.flat().filter((child) => child !== null && child !== undefined && child !== ''));
  return node;
}

export function showAlert(text) {
  const box = $('#alert');
  box.textContent = text || '';
  box.hidden = !text;
  if (text) box.scrollIntoView({ block: 'center', behavior: 'smooth' });
}

// A part after "#" that names an element on the page, such as "#main", is a jump within the page, never a new link.
export const jumpsWithin = (hash) => hash.length > 1 && document.getElementById(hash.slice(1)) !== null;

// "Skip to content" moves to the main part of the page without changing its address. Where the part after "#" holds
// what the page shows (a receipt's wallet and signatures, a statement to check), a jump must not replace it: the page
// would take it for a new link, and a link copied or shared afterwards would have lost it.
export function skipKeepsAddress() {
  const skip = document.querySelector('a.skip');
  skip?.addEventListener('click', (event) => {
    const main = document.getElementById(skip.hash.slice(1));
    if (!main) return;
    event.preventDefault();
    main.tabIndex = -1;
    main.focus();
  });
}

// "1234567.5" becomes "1,234,567.5". Money stays as text, so no digits are lost.
export function group(text) {
  const [whole, part] = String(text).split('.');
  return whole.replace(/\B(?=(\d{3})+(?!\d))/g, ',') + (part === undefined ? '' : `.${part}`);
}

export const money = (value, currency) => `${group(value)} ${currency.toUpperCase()}`;
export const cents = (value) => BigInt(value.replace('.', ''));  // values always have exactly two decimal places

export function fromCents(total) {
  const text = total.toString().padStart(3, '0');
  return `${text.slice(0, -2)}.${text.slice(-2)}`;
}

export const short = (address) => `${address.slice(0, 4)}…${address.slice(-4)}`;
export const when = (iso) => `${iso.slice(0, 10)} ${iso.slice(11, 16)} UTC`;

export function month(text) {
  const [year, number] = text.split('-').map(Number);
  return new Intl.DateTimeFormat('en', { month: 'short', year: 'numeric', timeZone: 'UTC' })
    .format(new Date(Date.UTC(year, number - 1, 1)));
}

// A Devnet copy of WalletSlip marks its pages (see network.py). Explorers show mainnet unless the link says otherwise.
// A copy served from a folder, such as /devnet, says so on its pages; every link and request then starts with it.
export const base = () => globalThis.document?.documentElement?.dataset?.base || '';
export const home = () => `${globalThis.location?.origin ?? ''}${base()}`;

export const cluster = () => (document.documentElement?.dataset?.network === 'devnet' ? '?cluster=devnet' : '');

export function explorer(kind, id, label) {
  return h('a', { href: `https://explorer.solana.com/${kind}/${encodeURIComponent(id)}${cluster()}`, target: '_blank',
    rel: 'noopener noreferrer', title: id }, label);
}

// A live receipt for one payment. The wallet and currency go after the "#", which browsers never send to a server.
export function receiptLink(signature, wallet, currency) {
  const extra = new URLSearchParams({ ...(currency && currency !== 'usd' ? { in: currency } : {}), for: wallet });
  return h('a', { href: `${base()}/receipt/${encodeURIComponent(signature)}#${extra}`, class: 'receipt-link', target: '_blank',
    rel: 'noopener' }, 'Receipt');
}

// A signed receipt's link. Everything after the "#" stays in the browser.
export function signedLink({ claim, signatures }, currency, origin = home()) {
  const extra = new URLSearchParams();
  if (currency && currency !== 'usd') extra.set('in', currency);
  extra.set('for', claim.to);
  extra.set('from', claim.from);
  extra.set('amount', claim.amount);
  extra.set('asset', claim.asset);
  if (claim.invoice) extra.set('invoice', claim.invoice);
  extra.set('purpose', claim.purpose);
  if (signatures.to) extra.set('rs', signatures.to);
  if (signatures.from) extra.set('ps', signatures.from);
  return `${origin}/receipt/${encodeURIComponent(claim.tx)}#${extra}`;
}

// The signed details in a link, or null when it has none.
export function signedFrom(options, signature) {
  if (!options.get('purpose') || !(options.get('rs') || options.get('ps'))) return null;
  const signatures = {};
  if (options.get('rs')) signatures.to = options.get('rs');
  if (options.get('ps')) signatures.from = options.get('ps');
  return { claim: { version: 1, tx: signature, from: options.get('from') || '', to: options.get('for') || '',
    asset: options.get('asset') || '', amount: options.get('amount') || '', invoice: options.get('invoice') || '',
    purpose: options.get('purpose') }, signatures };
}

// "the receiver and the payer", from a receipt's signatures.
export function signedBy(signatures) {
  const sides = [signatures.to && 'the receiver', signatures.from && 'the payer'].filter(Boolean);
  return sides.join(' and ') || 'nobody yet';
}

// A signed receipt kept in a statement, as the receipt link that shows it.
export function statementReceiptLink(row, wallet, currency) {
  const { receipt } = row;
  return signedLink({ claim: { tx: row.signature, from: receipt.from, to: wallet, amount: row.amount, asset: row.asset,
    invoice: receipt.invoice, purpose: receipt.purpose }, signatures: receipt.signatures }, currency);
}

export function senders(list) {
  if (!list.length) return ['sender unknown'];
  return list.slice(0, 3).flatMap((a, i) => [i ? ', ' : '', explorer('address', a, short(a))])
    .concat(list.length > 3 ? ` and ${list.length - 3} more` : '');
}

// A request to WalletSlip. `signal` lets the caller stop it. `wait` is the most milliseconds to wait for an answer:
// quick requests pass one, so a request that never ends cannot leave the page waiting for ever. Long work, such as a
// scan, passes none. A refusal from WalletSlip throws an Error with its message and its HTTP status.
export async function post(url, body, signal, wait = 0) {
  const { response } = await send(url, body, signal, wait, false);
  return response;
}

// The same, but reads the answer too, within the same wait.
export async function postJson(url, body, wait) {
  const { answer } = await send(url, body, null, wait, true);
  return answer;
}

// A GET that reads its answer within `wait` milliseconds, so a page never waits for ever on one.
export async function getJson(url, wait) {
  const { answer } = await send(url, undefined, null, wait, true, 'GET');
  return answer;
}

// How long the longer requests may take: making a statement or checking one reads up to 200 payments from Solana's
// free servers, and a receipt reads its transaction and prices. Long, but never for ever.
export const STATEMENT_WAIT = 600_000;
export const RECEIPT_LOAD_WAIT = 120_000;
export const QUICK_WAIT = 30_000;

async function send(url, body, signal, wait, read, method = 'POST') {
  // With no wait, the caller's own signal goes to the request, so it can still stop the answer being read after this
  // returns, as a scan's Stop button does. With a wait, a timer can stop it too.
  const stop = wait ? new AbortController() : null;
  const timer = stop ? setTimeout(() => stop.abort(), wait) : null;
  const abort = () => stop.abort();
  if (stop) signal?.addEventListener('abort', abort);
  try {
    const response = await fetch(url.startsWith('/') ? `${base()}${url}` : url, method === 'GET' ? { signal: stop ? stop.signal : signal }
      : { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
        signal: stop ? stop.signal : signal });
    if (!response.ok) {
      const answer = await response.json().catch(() => ({}));
      throw Object.assign(new Error(answer.error || 'Something went wrong. Please try again.'),
        { status: response.status });
    }
    return { response, answer: read ? await response.json() : null };
  } catch (error) {
    if (error.status) throw error;
    if (signal?.aborted) throw error;  // the caller stopped it
    if (stop?.signal.aborted) throw new Error('WalletSlip took too long to answer. Please try again.');
    throw new Error('Could not reach WalletSlip. Check your internet connection and try again.');
  } finally {
    clearTimeout(timer);
    if (stop) signal?.removeEventListener('abort', abort);
  }
}

export const bankSource = () => ['. Exchange rates by the Central Bank of Kenya, from ',
  h('a', { href: 'https://frankfurter.dev', rel: 'noopener' }, 'Frankfurter')];

// The statement as a printable document. The Make and Check pages both use it.
export function renderStatement(target, payload, { signed, fingerprint, link }) {
  const { totals, currency } = payload;
  const most = Math.max(...totals.by_month.map((row) => Number(row.value)), 0.01);
  target.replaceChildren(
    h('div', { class: 'paper-top' },
      h('div', {}, h('p', { class: 'kicker' }, 'Income statement'),
        h('h2', {}, payload.name || 'Crypto income'),
        h('p', { class: 'hint' }, `${payload.period.from} to ${payload.period.to} (UTC)`)),
      h('div', { class: 'total' }, h('span', {}, 'Total value when received'),
        h('strong', {}, money(totals.value, currency)),
        h('span', {}, `${totals.count} ${totals.count === 1 ? 'payment' : 'payments'}`))),
    h('dl', { class: 'facts' },
      h('dt', {}, 'Wallet'), h('dd', { class: 'mono' }, payload.wallet),
      h('dt', {}, 'Signed by the wallet'), h('dd', {}, signed),
      link && h('dt', {}, 'Check it'),
      link && h('dd', {}, h('a', { href: link, rel: 'noopener' }, 'Click here to check this statement'),
        h('small', { class: 'hint block' }, 'A printed copy cannot be clicked. Ask for the file instead.')),
      h('dt', {}, 'Fingerprint'), h('dd', { class: 'mono' }, fingerprint),
      h('dt', {}, 'Made on'), h('dd', {}, when(payload.created_at))),
    h('div', { class: 'grid' },
      h('div', {}, h('h3', {}, 'By month'), h('ul', { class: 'bars' }, totals.by_month.map((row) =>
        h('li', {}, h('span', {}, month(row.month)),
          h('meter', { min: 0, max: most, value: Number(row.value), 'aria-hidden': 'true' }),
          h('strong', {}, money(row.value, currency)))))),
      h('div', {}, h('h3', {}, 'By asset'), h('table', {}, h('tbody', {}, totals.by_asset.map((row) =>
        h('tr', {}, h('td', {}, `${group(row.amount)} ${row.asset}`),
          h('td', { class: 'num' }, money(row.value, currency)))))))),
    h('h3', {}, 'Payments'),
    h('div', { class: 'scroll' }, h('table', { class: 'lines' },
      h('thead', {}, h('tr', {}, ['Received', 'From', 'Amount', `Price (${currency.toUpperCase()})`, 'Value']
        .map((text, i) => h('th', { class: i > 1 && 'num', scope: 'col' }, text)))),
      h('tbody', {}, payload.payments.map((row) => h('tr', {},
        h('td', {}, explorer('tx', row.signature, when(row.received_at)), ' · ',
          receiptLink(row.signature, payload.wallet, currency), row.label && h('small', {}, `Label: ${row.label}`),
          row.receipt && h('small', { class: 'receipt-row' }, `Signed receipt: ${row.receipt.invoice
            ? `invoice ${row.receipt.invoice}, ` : ''}for "${row.receipt.purpose}", signed by `
            + `${signedBy(row.receipt.signatures)}. `, h('a', { href: statementReceiptLink(row, payload.wallet,
            currency), rel: 'noopener' }, 'Check it'))),
        h('td', {}, senders(row.senders)),
        h('td', { class: 'num' }, `${group(row.amount)} ${row.asset}`),
        h('td', { class: 'num' }, group(shortPrice(row.price)), h('small', {}, `at ${row.price_at.slice(11, 16)} UTC`),
          row.rate && h('small', {}, `${workingPrice(row.usd_price)} USD x ${group(row.rate)}`,
            h('span', { class: 'nowrap' }, ` (${row.rate_day})`))),
        h('td', { class: 'num' }, money(row.value, currency))))))),
    h('p', { class: 'source' }, 'Price data by ',
      h('a', { href: 'https://www.coingecko.com?utm_source=walletslip&utm_medium=referral', rel: 'noopener' },
        'CoinGecko'), currency === 'kes' ? bankSource() : '',
      '. Each payment uses the recorded price closest to when it arrived.',
      currency === 'kes' ? ' KES prices are the dollar price x the rate for the date shown: that day in Nairobi, '
        + 'or the last one before a weekend or holiday. The dollar price may be rounded here. The file has every '
        + 'digit.' : ''),
    h('p', { class: 'hint' }, 'The name and labels were typed by the wallet\'s owner, and nobody has checked them. This '
      + 'statement shows what the wallet received. It does not prove who paid, why they paid, or that the owner has '
      + 'no other income. It is not tax advice.'),
    ...(payload.payments.some((row) => row.receipt) ? [h('p', { class: 'hint' }, 'A signed receipt shows that the '
      + 'wallets that signed it approved what that payment was for. It does not prove who owns those wallets, or that '
      + 'anything was delivered.')] : []));
}

// A dollar price with enough digits for "price x rate" to match the KES price shown. It works on the text, so there are
// no floating point mistakes.
export function workingPrice(text) {
  const [whole, part = ''] = String(text).split('.');
  const digits = Math.max(6, part.search(/[1-9]/) + 6);
  let units = BigInt(whole + part.padEnd(digits, '0').slice(0, digits));
  if (part[digits] >= '5') units += 1n;
  const all = units.toString().padStart(digits + 1, '0');
  return group(`${all.slice(0, -digits)}.${all.slice(-digits)}`.replace(/\.?0+$/, ''));
}

export function shortPrice(text) {
  const value = Number(text);
  return value >= 100 ? value.toFixed(2) : value.toFixed(4);
}
