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

export function explorer(kind, id, label) {
  return h('a', { href: `https://explorer.solana.com/${kind}/${encodeURIComponent(id)}`, target: '_blank',
    rel: 'noopener noreferrer', title: id }, label);
}

// A live receipt for one payment. The wallet and currency go after the "#", which browsers never send to a server.
export function receiptLink(signature, wallet, currency) {
  const extra = new URLSearchParams({ ...(currency && currency !== 'usd' ? { in: currency } : {}), for: wallet });
  return h('a', { href: `/receipt/${encodeURIComponent(signature)}#${extra}`, class: 'receipt-link', target: '_blank',
    rel: 'noopener' }, 'Receipt');
}

export function senders(list) {
  if (!list.length) return ['sender unknown'];
  return list.slice(0, 3).flatMap((a, i) => [i ? ', ' : '', explorer('address', a, short(a))])
    .concat(list.length > 3 ? ` and ${list.length - 3} more` : '');
}

export async function post(url, body, signal) {
  let response;
  try {
    response = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body), signal });
  } catch (error) {
    if (error.name === 'AbortError') throw error;
    throw new Error('Could not reach WalletSlip. Check your internet connection and try again.');
  }
  if (!response.ok) {
    const answer = await response.json().catch(() => ({}));
    throw new Error(answer.error || 'Something went wrong. Please try again.');
  }
  return response;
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
          receiptLink(row.signature, payload.wallet, currency), row.label && h('small', {}, `Label: ${row.label}`)),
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
      + 'no other income. It is not tax advice.'));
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
