// A receipt for one Solana transaction. Everything from Solana or CoinGecko is added as text, never as HTML.
import { $, bankSource, explorer, group, h, short, showAlert, workingPrice } from './common.js';

const SIGNATURE = /[1-9A-HJ-NP-Za-km-z]{80,90}/;
const PRICE_SOURCE = () => h('a', { href: 'https://www.coingecko.com?utm_source=walletslip&utm_medium=referral',
  rel: 'noopener' }, 'CoinGecko');
let receipt = null;

// ------------------------------------------------------------------------------------- small helpers
const strip = (text) => String(text).replace(/^-/, '');
const amount = (text) => group(strip(text));
const money = (text, currency) => `${group(strip(text))} ${currency.toUpperCase()}`;

// A price with sensible digits: 2 places from 100, 4 from 1, and 6 significant digits below that.
function priceText(text) {
  const value = Number(text);
  if (!Number.isFinite(value) || value <= 0) return String(text);
  if (value >= 100) return group(value.toFixed(2));
  if (value >= 1) return group(value.toFixed(4));
  return String(Number(value.toPrecision(6)));
}

function symbol(key) {
  const asset = receipt.assets[key];
  return asset?.symbol || `unlisted token ${short(key)}`;
}

function whenText(iso) {
  const date = new Date(iso);
  const local = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(date);
  return `${local} (your time) · ${iso.slice(0, 10)} ${iso.slice(11, 19)} UTC`;
}

function address(who, label) {
  return explorer('address', who, label || short(who));
}

function people(list) {
  if (!list?.length) return ['unknown'];
  return list.slice(0, 3).flatMap((who, i) => [i ? ', ' : '', address(who)])
    .concat(list.length > 3 ? ` and ${list.length - 3} more` : '');
}

function change(line) {
  const value = line.now?.change;
  if (value === undefined || value === null) return '';
  const number = Number(value);
  if (number === 0) return 'no change since';
  return `${number > 0 ? 'up' : 'down'} ${group(strip(value))}% since`;
}

// ------------------------------------------------------------------------------------- the receipt
function headline() {
  const { kind, lines, story } = receipt;
  const first = lines[0];
  switch (kind) {
    case 'received': return `Received ${amount(lines[0].amount)} ${symbol(story.asset)}`;
    case 'sent': return `Sent ${amount(first.amount)} ${symbol(story.asset)}`;
    case 'swap': return `Swapped ${amount(lines[0].amount)} ${symbol(lines[0].asset)} for ${amount(lines[1].amount)} `
      + `${symbol(lines[1].asset)}`;
    case 'failed': return 'This transaction failed';
    case 'none': return 'Nothing moved for this wallet';
    default: return 'Transaction';
  }
}

function worth() {
  const { kind, lines, currency, story } = receipt;
  if (!['sent', 'received'].includes(kind)) return [];
  const line = lines.find((l) => l.asset === story.asset);
  if (!line?.then) return [h('p', { class: 'warn' }, line?.problem || 'No price for this asset.')];
  const parts = [h('p', { class: 'worth' }, h('strong', {}, money(line.then.value, currency)), ' when it happened')];
  if (line.now) {
    const moved = change(line);
    parts.push(h('p', { class: 'hint' }, `Worth ${money(line.now.value, currency)} today`
      + `${moved ? `: ${symbol(line.asset)} is ${moved}` : ''}.`));
  }
  return parts;
}

function facts() {
  const { kind, story, fee, currency, time, signature } = receipt;
  const rows = [];
  if (kind === 'sent' || kind === 'received') {
    rows.push(['From', people(story.from)], ['To', people(story.to)]);
  } else {
    rows.push(['Wallet', address(receipt.wallet, receipt.wallet)]);
  }
  rows.push(['When', whenText(time)]);
  const feeValue = fee.then ? ` (${money(fee.then.value, currency)})` : '';
  rows.push(['Network fee', [`${amount(fee.amount)} SOL${feeValue}, paid by `, address(fee.payer)]]);
  rows.push(['Status', receipt.ok ? 'Final on Solana. It cannot be reversed.' : 'Failed. Nothing moved except the '
    + 'network fee.']);
  rows.push(['Transaction', [h('span', { class: 'mono' }, short(signature)), ' · ',
    explorer('tx', signature, 'Solana Explorer'), ' · ',
    h('a', { href: `https://solscan.io/tx/${encodeURIComponent(signature)}`, target: '_blank',
      rel: 'noopener noreferrer' }, 'Solscan')]]);
  return h('dl', { class: 'facts' }, rows.flatMap(([title, value]) => [h('dt', {}, title), h('dd', {}, value)]));
}

function table() {
  const { lines, currency } = receipt;
  if (!lines.length) return null;
  return h('div', { class: 'scroll' }, h('table', { class: 'moved' },
    h('thead', {}, h('tr', {}, ['What moved', 'Amount', 'Then', 'Today'].map((text, i) =>
      h('th', { scope: 'col', class: i ? 'num' : '' }, text)))),
    h('tbody', {}, lines.map((line) => h('tr', {},
      h('td', {}, Number(line.amount) < 0 ? 'Out' : 'In', h('small', {}, receipt.assets[line.asset]?.name || '')),
      h('td', { class: 'num' }, `${amount(line.amount)} ${symbol(line.asset)}`),
      h('td', { class: 'num' }, line.then ? money(line.then.value, currency) : 'no price'),
      h('td', { class: 'num' }, line.now ? money(line.now.value, currency) : '-',
        change(line) && h('small', {}, change(line))))))));
}

function swapNote() {
  const { kind, story, currency } = receipt;
  if (kind !== 'swap' || story.difference === undefined) return null;
  const less = Number(story.difference) < 0;
  return h('p', { class: 'callout-line' }, `At CoinGecko's prices then, you got ${money(story.difference, currency)} `
    + `${less ? 'less' : 'more'} than you gave${story.share ? ` (${group(strip(story.share))}%)` : ''}. Hourly prices `
    + 'are rough for a swap: for its exact cost, use Swaplytics.');
}

function valuation() {
  const { lines, fee, currency } = receipt;
  const seen = new Set();
  const items = [...lines, fee].filter((line) => {
    if (seen.has(line.asset)) return false;
    seen.add(line.asset);
    return true;
  }).map((line) => {
    if (!line.then) return h('li', {}, `${symbol(line.asset)}: ${line.problem}`);
    const gap = line.then.gap_minutes;
    const text = `1 ${symbol(line.asset)} = ${priceText(line.then.price)} ${currency.toUpperCase()} at `
      + `${line.then.at.slice(11, 16)} UTC, ${gap ? `${gap} ${gap === 1 ? 'minute' : 'minutes'} from the transaction`
        : 'when it happened'}`;
    return h('li', {}, text,
      line.then.rate && h('small', { class: 'block hint' }, `${workingPrice(line.then.usd_price)} USD x `
        + `${group(line.then.rate)} (Central Bank of Kenya rate for ${line.then.rate_day})`),
      line.now && h('small', { class: 'block hint' }, `Today: 1 ${symbol(line.asset)} = ${priceText(line.now.price)} `
        + `${currency.toUpperCase()}`),
      line.note && h('small', { class: 'block warn' }, line.note));
  });
  return [h('h3', {}, 'How we valued it'), h('ul', { class: 'plain-list' }, items)];
}

function notes() {
  const found = [];
  for (const deposit of receipt.deposits) {
    found.push(h('li', {}, `${amount(deposit.sol)} SOL was paid by `, people(deposit.paid_by), ' to open a token '
      + 'account for ', address(deposit.owner), '. It stays in that account, so it is not a payment.'));
  }
  if (receipt.lines.some((line) => !receipt.assets[line.asset]?.listed)) {
    found.push(h('li', {}, 'An unlisted token is shown by its address, never by the name it gives itself, because '
      + 'anyone can create a token called "USDC".'));
  }
  if (!receipt.chosen) {
    found.push(h('li', {}, 'This shows the transaction from the side of the wallet that paid the fee. Add your own '
      + 'address to see it from your side.'));
  }
  return found.length ? [h('h3', {}, 'Good to know'), h('ul', { class: 'plain-list' }, found)] : [];
}

function everyone() {
  if (receipt.parties.length < 2) return null;
  return h('details', { class: 'more' }, h('summary', {}, 'Everyone\'s changes in this transaction'),
    h('ul', { class: 'plain-list' }, receipt.parties.map((party) => h('li', {}, address(party.owner), ': ',
      party.changes.map((c) => `${Number(c.amount) < 0 ? '-' : '+'}${amount(c.amount)} ${symbol(c.asset)}`)
        .join(', ')))),
    receipt.more_parties ? h('p', { class: 'hint' }, `And ${receipt.more_parties} more.`) : null);
}

function render(data) {
  receipt = data;
  const badge = receipt.ok ? h('p', { class: 'badge good' }, '✓ Final on Solana')
    : h('p', { class: 'badge bad' }, '✕ Failed on Solana');
  $('#receipt').replaceChildren(...[
    h('div', { class: 'paper-top' },
      h('div', {}, h('p', { class: 'kicker' }, 'Receipt'), h('h2', {}, headline()), ...worth()), badge),
    facts(), table(), swapNote(), ...valuation(), ...notes(), everyone(),
    h('p', { class: 'source' }, 'Price data by ', PRICE_SOURCE(), receipt.currency === 'kes' ? bankSource() : '',
      '. This receipt is read again from Solana and CoinGecko every time its link is opened, so it cannot be edited.'),
    h('p', { class: 'hint check-link' }, 'Check this receipt: ', h('a', { href: location.href }, location.href)),
  ].filter(Boolean));
  document.title = `${headline()} | WalletSlip receipt`;
  $('#done').hidden = false;
  $('#receipt').focus();
}

// ------------------------------------------------------------------------------------- loading and sharing
function linkFor(signature, currency, wallet) {
  const extra = new URLSearchParams();
  if (currency && currency !== 'usd') extra.set('in', currency);
  if (wallet) extra.set('for', wallet);
  const hash = extra.toString();
  return `${location.origin}/receipt/${encodeURIComponent(signature)}${hash ? `#${hash}` : ''}`;
}

async function load(signature) {
  const options = new URLSearchParams(location.hash.slice(1));
  const currency = options.get('in') || 'usd';
  const wallet = options.get('for') || '';
  $('#tx').value = signature;
  $('#wallet').value = wallet;
  if ([...$('#currency').options].some((o) => o.value === currency)) $('#currency').value = currency;
  $('#intro').hidden = true;
  $('#ask').hidden = true;
  $('#working').hidden = false;
  showAlert('');
  try {
    const query = new URLSearchParams({ currency });
    if (wallet) query.set('wallet', wallet);
    const response = await fetch(`/api/receipt/${encodeURIComponent(signature)}?${query}`);
    const answer = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(answer.error || 'Something went wrong. Please try again.');
    render(answer);
  } catch (error) {
    $('#ask').hidden = false;
    showAlert(error instanceof TypeError ? 'Could not reach WalletSlip. Check your internet connection.' : error.message);
  } finally {
    $('#working').hidden = true;
  }
}

function ask(event) {
  event.preventDefault();
  const found = $('#tx').value.match(SIGNATURE);
  if (!found) {
    showAlert('That is not a Solana transaction ID or link. Copy it from your wallet app or an explorer.');
    $('#tx').focus();
    return;
  }
  location.assign(linkFor(found[0], $('#currency').value, $('#wallet').value.trim()));
}

async function share() {
  const url = location.href;
  if (navigator.share) {
    try {
      await navigator.share({ title: 'Solana receipt', text: headline(), url });
      return;
    } catch (error) {
      if (error.name === 'AbortError') return;
    }
  }
  await copy();
}

async function copy() {
  try {
    await navigator.clipboard.writeText(location.href);
    $('#copied').textContent = 'The link was copied.';
  } catch {
    $('#copied').textContent = `Copy this link: ${location.href}`;
  }
}

async function start() {
  $('#ask').addEventListener('submit', ask);
  $('#share').addEventListener('click', share);
  $('#copy').addEventListener('click', copy);
  $('#print').addEventListener('click', () => window.print());
  try {
    const answer = await (await fetch('/api/options')).json();
    $('#currency').replaceChildren(...Object.entries(answer.currencies)
      .map(([code, name]) => h('option', { value: code }, `${name} (${code.toUpperCase()})`)));
  } catch {
    $('#currency').replaceChildren(h('option', { value: 'usd' }, 'US dollar (USD)'));
  }
  const found = decodeURIComponent(location.pathname.replace(/^\/receipt\/?/, '')).match(SIGNATURE);
  if (found) await load(found[0]);
  window.addEventListener('hashchange', () => found && load(found[0]));
}

start();
