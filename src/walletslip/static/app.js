import { $, QUICK_WAIT, STATEMENT_WAIT, bankSource, cents, explorer, fromCents, getJson, group, h, home, money, post, postJson,
  receiptLink, renderStatement, senders, short, shortPrice, showAlert, signedBy, signedLink, when, workingPrice }
  from './common.js';
import { checkLink } from './link.js';
import { MAX_LINKS, RECEIPT_WAIT, UNCHECKED, checkLines, cursorOf, linksIn, receiptWords, restoreCursor }
  from './receipts.js';
import { connectWallet, hasWallet, signAs, signMessage, walletAppLinks } from './wallet.js';

let options = null;
let scan = null;        // the last scan's results
let made = null;        // { payload, fingerprint, message, signature, link }
let running = null;     // AbortController for the scan in progress
const picked = new Map();  // payment id -> label
const attached = new Map();  // payment id -> a signed receipt for it: { from, invoice, purpose, signatures }
const fromReceipts = new Set();  // payments selected only because a signed receipt was pasted for them
let reading = 0;       // which paste of receipt links is being checked; an older check's answer is dropped
let checking = null;   // the check of the pasted receipts, while it runs
let waitingFor = '';  // why the statement must wait for the pasted receipts, or '' when it need not
const judged = new Map();  // link -> WalletSlip's answer, for links it judged: pasted again, they are not checked again
const linkFor = new Map();  // payment id -> the link its attached receipt came from
const drafts = new Map();   // payment id -> { invoice, purpose } typed into its receipt form so far
let signing = null;         // the payment whose receipt form is open
// "Start again" begins a new session. A flow that waits (for WalletSlip, Solana or a wallet app) notes the session it
// began in, and drops its answer if the person has started again meanwhile, so an old answer never lands on a new
// statement, or on a page with no scan at all.
let session = 0;

const day = (date) => date.toISOString().slice(0, 10);

// ------------------------------------------------------------------------------------- steps
function go(step) {
  for (const n of [1, 2, 3]) $(`#step-${n}`).hidden = n !== step;
  $('#working').hidden = step !== 0;
  $('#intro').hidden = step !== 1;
  document.querySelectorAll('.steps li').forEach((item) => {
    const number = Number(item.dataset.step);
    item.toggleAttribute('aria-current', number === (step || 1));
    if (number === (step || 1)) item.setAttribute('aria-current', 'step');
    item.classList.toggle('done', number < step);
  });
  if (step > 1) $(`#h${step}`).focus();
  window.scrollTo({ top: 0 });
}

function restart() {
  session += 1;
  document.body.classList.remove('unsigned-statement');
  picked.clear();
  attached.clear();
  fromReceipts.clear();
  linkFor.clear();
  drafts.clear();
  signing = null;
  reading += 1;
  waitingFor = '';
  judged.clear();
  $('#receipts').value = '';
  $('#receipts-found').replaceChildren();
  scan = made = null;
  $('#sure').checked = false;
  showAlert('');
  go(1);
}

// ------------------------------------------------------------------------------------- step 1
function period() {
  const now = new Date();
  const today = day(now);
  const [year, monthNumber] = [now.getUTCFullYear(), now.getUTCMonth()];
  switch ($('#preset').value) {
    case 'last-month': return [day(new Date(Date.UTC(year, monthNumber - 1, 1))),
      day(new Date(Date.UTC(year, monthNumber, 0)))];
    case 'year': return [`${year}-01-01`, today];
    case 'custom': return [$('#first').value, $('#last').value];
    default: return [day(new Date(now - (Number($('#preset').value) - 1) * 864e5)), today];
  }
}

function showProgress({ step, done, total }, started) {
  const titles = { accounts: 'Finding your accounts…', transactions: 'Reading your payments from Solana…',
    prices: 'Finding the price at each payment…' };
  $('#work-title').textContent = titles[step] || 'Working…';
  const bar = $('#bar');
  if (!total) { bar.removeAttribute('value'); $('#work-detail').textContent = ''; return; }
  bar.value = done / total;
  let text = step === 'prices' ? `${done} of ${total} payments` : `${done} of ${total} transactions`;
  if (done >= 5 && done < total && step === 'transactions') {
    const left = Math.ceil(((Date.now() - started) / done) * (total - done) / 1000);
    text += left > 90 ? `, about ${Math.round(left / 60)} minutes left`
      : `, about ${Math.max(5, Math.ceil(left / 5) * 5)} seconds left`;
  }
  if (step === 'prices' && !options.full_history) text += '. Free price data can take a minute.';
  $('#work-detail').textContent = text;
}

async function find(event) {
  event.preventDefault();
  if (running) return;
  showAlert('');
  const [first, last] = period();
  running = new AbortController();
  const mine = session;
  go(0);
  showProgress({ step: 'accounts' });
  try {
    const response = await post('/api/scan', { wallet: $('#wallet').value.trim(), first, last,
      currency: $('#currency').value, own_wallets: $('#own').value.split(/[\s,]+/).filter(Boolean) },
    running.signal);
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let text = '';
    let started = 0;
    let result = null;
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      text += decoder.decode(value, { stream: true });
      const lines = text.split('\n');
      text = lines.pop();
      for (const line of lines) {
        const update = JSON.parse(line);
        if (update.error) throw new Error(update.error);
        if (update.result) { result = update.result; continue; }
        if (update.step === 'transactions' && !started) started = Date.now();
        showProgress(update, started);
      }
    }
    // Never show part of a list as if it were complete.
    if (mine !== session) return;
    if (!result) {
      throw new Error('The connection stopped before we finished, so we show nothing rather than part of the list. '
        + 'Please try again.');
    }
    scan = result;
    picked.clear();
    attached.clear();
    fromReceipts.clear();
    linkFor.clear();
    drafts.clear();
    signing = null;
    reading += 1;
    waitingFor = '';
    scan.payments.filter((p) => p.suggested).forEach((p) => picked.set(p.id, ''));
    renderReview();
    go(2);
    if ($('#receipts').value.trim()) readReceipts();  // links pasted before: check them against this list
  } catch (error) {
    go(1);
    if (error.name !== 'AbortError') showAlert(error.message);
  } finally {
    running = null;
  }
}

// ------------------------------------------------------------------------------------- step 2
function updateTotal() {
  const chosen = scan.payments.filter((p) => picked.has(p.id));
  $('#selected-total').textContent = money(fromCents(chosen.reduce((sum, p) => sum + cents(p.value), 0n)),
    scan.currency);
  $('#selected-count').textContent = `${chosen.length} ${chosen.length === 1 ? 'payment' : 'payments'}`;
  const likely = scan.payments.filter((p) => p.suggested);
  $('#toggle').textContent = likely.every((p) => picked.has(p.id)) ? 'Clear all' : 'Select all';
  $('#toggle').hidden = !likely.length;
}

function row(payment) {
  const priced = payment.value !== null;
  const box = h('input', { type: 'checkbox', id: `p-${payment.id}`, checked: picked.has(payment.id),
    disabled: !priced });
  const label = h('input', { class: 'label', id: `label-${payment.id}`, maxlength: 80,
    placeholder: 'Add a label, such as the client',
    'aria-label': `Label for the payment on ${when(payment.received_at)}`, value: picked.get(payment.id) || '',
    oninput: () => picked.has(payment.id) && picked.set(payment.id, label.value) });
  label.hidden = !picked.has(payment.id);
  box.addEventListener('change', () => {
    if (box.checked) picked.set(payment.id, label.value); else picked.delete(payment.id);
    fromReceipts.delete(payment.id);  // the person chose it themselves now
    label.hidden = !box.checked;
    updateTotal();
  });
  const gap = payment.price_gap_minutes;
  return h('li', {}, box,
    h('div', { class: 'pay' },
      h('label', { for: `p-${payment.id}`, class: 'pay-top' },
        h('strong', {}, `${group(payment.amount)} ${payment.asset}`),
        h('strong', { class: priced ? 'num' : 'num muted' }, priced ? money(payment.value, scan.currency)
          : 'Not priced')),
      h('p', { class: 'hint' }, explorer('tx', payment.signature, when(payment.received_at)), ' · from ',
        senders(payment.senders), ' · ', receiptLink(payment.signature, scan.wallet, scan.currency)),
      priced ? h('p', { class: 'hint' }, `1 ${payment.asset} = ${group(shortPrice(payment.price))} `
        + `${scan.currency.toUpperCase()} at ${payment.price_at.slice(11, 16)} UTC, `
        + (gap ? `${gap} ${gap === 1 ? 'minute' : 'minutes'} from the payment` : 'when the payment arrived'))
        : h('p', { class: 'warn' }, payment.price_problem),
      payment.rate && h('p', { class: 'hint' }, `${workingPrice(payment.usd_price)} USD x ${group(payment.rate)} `
        + `(Central Bank of Kenya rate for ${payment.rate_day})`),
      payment.note && h('p', { class: 'warn' }, payment.note),
      payment.reason && h('p', { class: 'warn' }, payment.reason),
      attached.has(payment.id) ? h('p', { class: 'attached' }, `✓ ${receiptWords(attached.get(payment.id))}`) : null,
      receiptPart(payment),
      label));
}

// ------------------------------------------------------------------------------------- signed receipts
// Each paste is checked from scratch: receipts that are no longer pasted stop being attached, and payments that were
// selected only because of them are unselected again. A receipt that WalletSlip or Solana could not check in time is
// not left out quietly: it says so, and the statement waits until it is pasted again (see receipts.js).
async function checkReceipts(turn) {
  for (const id of fromReceipts) picked.delete(id);
  fromReceipts.clear();
  attached.clear();
  linkFor.clear();
  const most = options.max_payments || MAX_LINKS;
  const { links: lines, count } = linksIn($('#receipts').value, most);
  // The lines are drawn once, then each one is changed in place as it is checked: never the whole list again.
  let items = [];
  const show = (results, changed) => {
    if (!changed || items.length !== results.length) {
      items = results.map(([kind, text]) => h('li', { class: kind }, text));
      $('#receipts-found').replaceChildren(...items);
      return;
    }
    for (const i of changed) {
      items[i].className = results[i][0];
      items[i].textContent = results[i][1];
    }
  };
  // First, so nothing from the last check is left showing. A paste over the limit is not drawn line by line: checkLines
  // says in one line that it is too long.
  show(count > most ? [] : lines.map(() => ['wait', 'Checking this receipt…']));
  renderReview();
  const done = await checkLines(lines, scan, (found, wait) => postJson('/api/receipt/check', found, wait),
    () => turn === reading, show, { known: judged, most, count });
  if (!done) return;  // the links changed while one was being checked
  for (const [id, receipt] of done.attached) {
    attached.set(id, receipt);
    linkFor.set(id, done.linkFor.get(id));
    if (!picked.has(id)) {
      picked.set(id, '');
      fromReceipts.add(id);
    }
  }
  waitingFor = done.why;
  renderReview();
}

function readReceipts() {
  reading += 1;
  const turn = reading;
  waitingFor = '';
  checking = checkReceipts(turn).catch(() => {
    if (turn !== reading) return;
    // Never leave a receipt waiting. Receipts are attached only once every one is checked, so none is: each line that
    // is not a refusal says so, and the statement waits until the links are pasted again.
    waitingFor = UNCHECKED;
    document.querySelectorAll('#receipts-found li:not(.fail)').forEach((line) => {
      line.className = 'fail';
      line.textContent = 'We could not finish checking this receipt. Paste it again.';
    });
  });
  return checking;
}

// ------------------------------------------------------------------------------------- making a receipt here
// A payment that can have a signed receipt: one sender paid this wallet, and it has a price for the statement.
const canSign = (payment) => ['payment', 'two_way'].includes(payment.kind) && payment.senders.length === 1
  && payment.value !== null;

function receiptPart(payment) {
  if (!canSign(payment)) return null;
  const receipt = attached.get(payment.id);
  if (receipt) return receipt.signatures.from ? null : payerPart(payment);
  if (signing !== payment.id) {
    return h('div', { class: 'buttons tight' }, h('button', { type: 'button', class: 'button quiet small',
      onclick: () => { signing = payment.id; renderReview(); document.getElementById(formId(payment, 'purpose'))?.focus(); } },
    'Create signed receipt'));
  }
  const draft = drafts.get(payment.id) || { invoice: '', purpose: '' };
  const keep = (name) => (event) => drafts.set(payment.id, { ...draft, ...drafts.get(payment.id), [name]: event.target.value });
  return h('form', { class: 'receipt-form', novalidate: true, onsubmit: (event) => signHere(event, payment) },
    h('p', { class: 'hint' }, `A receipt for ${group(payment.amount)} ${payment.asset} from ${short(payment.senders[0])}`
      + `, on ${when(payment.received_at)}. You sign what it was for with your wallet. Signing is free and cannot move `
      + 'money. It shows that your wallet approved these details, not who you are, or that anything was delivered.'),
    h('div', { class: 'field' }, h('label', { for: formId(payment, 'invoice') }, 'Invoice number (optional)'),
      h('input', { id: formId(payment, 'invoice'), name: 'invoice', maxlength: 40, value: draft.invoice,
        autocomplete: 'off', oninput: keep('invoice') })),
    h('div', { class: 'field' }, h('label', { for: formId(payment, 'purpose') }, 'What it was for'),
      h('input', { id: formId(payment, 'purpose'), name: 'purpose', maxlength: 120, value: draft.purpose,
        autocomplete: 'off', placeholder: 'Such as: Website design, November', oninput: keep('purpose') })),
    hasWallet() ? null : h('p', { class: 'warn' }, 'Signing needs a wallet app in this browser, such as Phantom or '
      + 'Solflare. You can also open the payment\'s Receipt, sign it there, and paste its link below.'),
    h('div', { class: 'buttons tight' }, h('button', { type: 'submit', class: 'button small' }, 'Sign with my wallet'),
      h('button', { type: 'button', class: 'button quiet small', onclick: () => { signing = null; renderReview(); } },
        'Cancel')));
}

function formId(payment, name) {
  return `${name}-${payment.signature.slice(0, 16)}-${payment.asset}`;
}

function payerPart(payment) {
  const link = linkFor.get(payment.id);
  return h('div', { class: 'payer-part' },
    h('p', { class: 'hint' }, `The payer, ${short(payment.senders[0])}, has not signed yet. Send them the link to sign `
      + 'it too, then paste the link they send back below: it replaces this one. A receipt that only you signed still '
      + 'goes in your statement.'),
    h('div', { class: 'buttons tight' },
      link ? h('button', { type: 'button', class: 'button quiet small', onclick: (event) => copyLink(event, link) },
        'Copy the link for the payer') : null,
      hasWallet() ? h('button', { type: 'button', class: 'button quiet small',
        onclick: (event) => payerSignsHere(event, payment) }, 'The payer signs here') : null));
}

async function copyLink(event, link) {
  try {
    await navigator.clipboard.writeText(link);
    event.target.textContent = 'Copied';
  } catch {
    showAlert(`Copy this link: ${link}`);
  }
}

// Put a receipt's link in the box, in place of the payment's earlier link, and check it like any pasted link.
function putLink(id, link) {
  const earlier = linkFor.get(id);
  const lines = linksIn($('#receipts').value).links.filter((line) => line !== earlier);
  $('#receipts').value = [...lines, link].join('\n');
  $('#receipts-box').open = true;
  return readReceipts();
}

async function signHere(event, payment) {
  event.preventDefault();
  showAlert('');
  const form = event.target;
  const invoice = form.elements.invoice.value;
  const purpose = form.elements.purpose.value.trim();
  if (!purpose) {
    showAlert('Say what the payment was for.');
    form.elements.purpose.focus();
    return;
  }
  const button = form.querySelector('button[type=submit]');
  button.disabled = true;
  const mine = session;
  try {
    const claimed = await postJson('/api/receipt/claim', { signature: payment.signature, to: scan.wallet,
      asset: payment.asset, invoice, purpose }, RECEIPT_WAIT);
    if (mine !== session) return;
    const { signature } = await signAs({ [claimed.claim.to]: 'receiver' }, claimed.message);
    if (mine !== session) return;
    signing = null;
    drafts.delete(payment.id);
    await putLink(payment.id, signedLink({ claim: claimed.claim, signatures: { to: signature } }, scan.currency));
  } catch (error) {
    if (mine === session) showAlert(error.message);
  } finally {
    button.disabled = false;
  }
}

// The payer countersigns on this device, with their own account in the wallet app.
async function payerSignsHere(event, payment) {
  showAlert('');
  const receipt = attached.get(payment.id);
  const claim = { version: 1, tx: payment.signature, from: receipt.from, to: scan.wallet, asset: payment.asset,
    amount: payment.amount, invoice: receipt.invoice, purpose: receipt.purpose };
  event.target.disabled = true;
  const mine = session;
  try {
    const checked = await postJson('/api/receipt/check', { claim, signatures: { to: receipt.signatures.to } },
      RECEIPT_WAIT);
    if (mine !== session) return;
    if (checked.overall !== 'one') throw new Error('This receipt did not pass its check, so it cannot be signed.');
    const { signature } = await signAs({ [claim.from]: 'payer' }, checked.message);
    if (mine !== session) return;
    await putLink(payment.id, signedLink({ claim, signatures: { to: receipt.signatures.to, from: signature } },
      scan.currency));
  } catch (error) {
    if (mine === session) showAlert(error.message);
  } finally {
    event.target.disabled = false;
  }
}

// Drawing the list again keeps the field being typed in, and the cursor in it (receipts.js says which fields have one).
function renderReview() {
  const typing = document.activeElement?.id ? document.activeElement : null;
  const where = cursorOf(typing);
  drawReview();
  const again = typing && document.getElementById(typing.id);
  if (again && again !== typing) {
    again.focus();
    restoreCursor(again, where);
  }
}

function drawReview() {
  const likely = scan.payments.filter((p) => p.suggested);
  const unsure = scan.payments.filter((p) => !p.suggested);
  $('#found').textContent = scan.payments.length
    ? `We checked every transaction from ${scan.first} to ${scan.last} and found ${scan.payments.length} `
      + `${scan.payments.length === 1 ? 'amount that' : 'amounts that'} arrived in a supported asset.`
    : `We checked every transaction from ${scan.first} to ${scan.last} and found no payments in a supported asset.`;
  const depegged = likely.filter((p) => p.note);
  const unpriced = scan.payments.filter((p) => p.value === null);
  $('#notes').replaceChildren(
    ...(depegged.length ? [h('div', { class: 'callout' }, h('p', {}, h('strong', {}, 'A stablecoin is not always '
      + 'worth exactly 1. '), depegged[0].note, ' We used the real price, not a guess.'))] : []),
    ...(unpriced.length ? [h('div', { class: 'callout' }, h('p', {}, h('strong', {}, `${unpriced.length} not priced. `),
      'We never guess a price, so you cannot add these to your statement.'))] : []));
  $('#rate-source').replaceChildren(...(scan.currency === 'kes' ? bankSource() : []));
  $('#likely').replaceChildren(...(likely.length ? likely.map(row)
    : [h('li', { class: 'empty' }, 'No likely payments in this period. Try other dates.')]));
  $('#unsure-box').hidden = !unsure.length;
  $('#unsure-title').textContent = `Check these (${unsure.length})`;
  $('#unsure').replaceChildren(...unsure.map(row));
  updateTotal();
}

function toggleAll() {
  const likely = scan.payments.filter((p) => p.suggested);
  const all = likely.every((p) => picked.has(p.id));
  likely.forEach((p) => (all ? picked.delete(p.id) : picked.has(p.id) || picked.set(p.id, '')));
  likely.forEach((p) => fromReceipts.delete(p.id));
  $('#likely').replaceChildren(...likely.map(row));
  updateTotal();
}

async function create(event) {
  event.preventDefault();
  const button = event.submitter || $('#confirm button[type=submit]');
  if (button.disabled) return;  // already making one: a second click while it waits must not make another
  button.disabled = true;
  showAlert('');
  const mine = session;
  try {
    for (let current = null; current !== checking;) {  // wait for the pasted receipts to be checked
      current = checking;
      await current;
    }
    if (waitingFor) return showAlert(waitingFor);
    if (!picked.size) return showAlert('Choose at least one payment.');
    if (picked.size > options.max_payments) {
      return showAlert(`A statement can have up to ${options.max_payments} payments. Choose fewer, or a shorter `
        + 'period.');
    }
    if (!$('#sure').checked) return showAlert('Please tick the box to confirm that these payments are your income.');
    const answer = await postJson('/api/statement', { wallet: scan.wallet, first: scan.first, last: scan.last,
      currency: scan.currency, name: $('#name').value,
      selected: [...picked].map(([id, label]) => ({ id, label, ...(attached.has(id) ? { receipt: attached.get(id) }
        : {}) })) }, STATEMENT_WAIT);
    if (mine !== session) return;
    made = { ...answer, signature: '', link: null };
    renderMade();
    go(3);
  } catch (error) {
    if (mine === session) showAlert(error.message);
  } finally {
    button.disabled = false;
  }
}

// ------------------------------------------------------------------------------------- step 3
function renderMade() {
  const { payload, fingerprint, signature } = made;
  $('#sign-box').classList.toggle('good', Boolean(signature));
  // A signed receipt covers one payment, and connecting a wallet signs nothing: the statement needs its own signature.
  const receipts = payload.payments.filter((row) => row.receipt).length;
  $('#sign-box').querySelector('strong').textContent = signature ? 'Signed'
    : receipts ? 'One more signature: the whole statement' : 'Sign it to make it yours';
  $('#sign-box').querySelector('p').textContent = !signature
    ? (receipts ? `Your ${receipts === 1 ? 'signed receipt covers one payment' : `${receipts} signed receipts each cover `
      + 'one payment'}. This signature covers the statement itself: every payment, value and total, so any change `
      + 'fails the check. ' : 'Connecting a wallet only shares its address. This signature covers every payment, '
      + 'value and total, so any change fails the check. ')
      + 'Your PDF, file and spreadsheet unlock once it is signed. Your wallet app will ask you to approve a message. '
      + 'It is free and cannot move your money.'
    : made.link ? 'Your statement is signed. Its PDF has a link that checks it, and you can also download the file. '
      + 'Any change to it will fail the check.'
      : 'Your statement is signed. Any change to it will fail the check. Download the file now.';
  $('#sign').hidden = Boolean(signature);
  // Signing is required: only the wallet's signature shows the statement is its owner's, so nothing leaves the page
  // before it. Printing from the browser's own menu shows a note instead of the statement (see style.css).
  for (const id of ['save-file', 'save-csv', 'print']) $(`#${id}`).disabled = !signature;
  document.body.classList.toggle('unsigned-statement', !signature);
  $('#save-hint').textContent = signature
    ? 'Download what you need now, because we do not keep a copy. Anyone can check the PDF\'s link, the PDF itself or '
      + 'the file on the Check page.'
    : 'Sign first. The PDF, the file and the spreadsheet unlock once your wallet has signed, so every copy shows the '
      + 'statement is yours.';
  renderStatement($('#statement'), payload, { fingerprint, link: made.link,
    signed: !signature ? 'No' : made.link ? 'Yes' : 'Yes. Use the file to check it.' });
  renderExtras(payload);
}

function renderExtras(payload) {
  const assets = payload.totals.by_asset.filter((row) => scan.today[row.asset]);
  const complete = assets.length === payload.totals.by_asset.length;
  const now = assets.reduce((sum, row) => sum + Number(row.amount) * Number(scan.today[row.asset]), 0);
  const others = Object.entries(options.currencies).filter(([code]) => code !== payload.currency);
  const choose = h('select', { id: 'local', onchange: showLocal }, h('option', { value: '' }, 'Choose a currency'),
    [...others, ...Object.entries(options.today_only)].map(([code, name]) => h('option', { value: code },
      `${name} (${code.toUpperCase()})`)));
  const box = h('div', {}, h('h3', {}, 'For reference'),
    h('p', { class: 'hint' }, 'These use today\'s prices. They are not part of your statement, and they are not what '
      + 'you were paid.'));
  if (complete && assets.length) {
    box.append(h('p', {}, 'If you had kept everything, it would be worth about ',
      h('strong', {}, money(now.toFixed(2), payload.currency)), ' now.'));
  }
  if (payload.currency === 'usd') {
    box.append(h('div', { class: 'field' }, h('label', { for: 'local' }, 'Show the total in another currency, at '
      + 'today\'s rate'), choose), h('p', { id: 'local-total', role: 'status' }));
  }
  box.append(h('p', { class: 'source' }, 'Price data by ',
    h('a', { href: 'https://www.coingecko.com?utm_source=walletslip&utm_medium=referral', rel: 'noopener' },
      'CoinGecko'), payload.currency === 'kes' ? bankSource() : ''));
  $('#extras').replaceChildren(box);
}

async function showLocal(event) {
  const code = event.target.value;
  const target = $('#local-total');
  target.textContent = '';
  if (!code) return;
  const mine = session;
  try {
    const answer = await getJson(`/api/rate/${encodeURIComponent(code)}`, QUICK_WAIT);
    // another currency was chosen meanwhile, or the person started again: that answer is the one to show
    if (event.target.value !== code || mine !== session) return;
    const total = (Number(made.payload.totals.value) * Number(answer.per_usd)).toFixed(2);
    target.textContent = `About ${money(total, code)} at today's rate (1 USD = ${group(answer.per_usd)} `
      + `${code.toUpperCase()}). ` + (code in options.currencies
      ? 'This is today\'s rate, not the rate on the days you were paid. To value each payment at its own day\'s '
        + 'rate, choose this currency in step 1.'
      : 'We do not have past rates for this currency, so this is not its value when you were paid.');
  } catch (error) {
    if (event.target.value !== code || mine !== session) return;
    target.textContent = error.message || 'Today\'s rate is not available. Please try again.';
  }
}

async function sign() {
  showAlert('');
  $('#sign').disabled = true;
  const mine = session;
  const statement = made;
  try {
    const signature = await signMessage(statement.payload.wallet, statement.message);
    if (mine !== session) return;
    statement.signature = signature;
    // Older browsers cannot pack a link. The file still works there.
    statement.link = await checkLink({ payload: statement.payload, signature, fingerprint: statement.fingerprint },
      home()).catch(() => null);
    if (mine !== session) return;
    renderMade();
  } catch (error) {
    if (mine === session) showAlert(error.message);
  } finally {
    $('#sign').disabled = false;
  }
}

function save(name, type, text) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const link = h('a', { href: url, download: name });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const fileName = (extension) => `walletslip-${made.payload.period.from}-to-${made.payload.period.to}.${extension}`;

function saveFile() {
  if (!made?.signature) return showAlert('Sign your statement first. Then you can download it.');
  save(fileName('json'), 'application/json', JSON.stringify({ payload: made.payload, signature: made.signature,
    fingerprint: made.fingerprint }, null, 2));
}

// Spreadsheets run cells that start with these characters as formulas, so such cells get a leading apostrophe.
export function csvCell(value) {
  const text = String(value);
  const safe = /^[=+\-@\t\r]/.test(text) ? `'${text}` : text;
  return `"${safe.replaceAll('"', '""')}"`;
}

function saveCsv() {
  if (!made?.signature) return showAlert('Sign your statement first. Then you can download it.');
  const { payload } = made;
  const currency = payload.currency.toUpperCase();
  const kes = payload.currency === 'kes';
  const rows = [['Received (UTC)', 'Label', 'From', 'Asset', 'Amount', `Price (${currency})`, 'Price time (UTC)',
    `Value (${currency})`, 'Price source', 'Transaction',
    ...(kes ? ['Price (USD)', 'CBK rate (KES for 1 USD)', 'CBK rate date'] : []),
    'Invoice (signed receipt)', 'For (signed receipt)', 'Receipt signed by'],
  ...payload.payments.map((p) => [p.received_at, p.label, p.senders.join(' '), p.asset, p.amount, p.price,
    p.price_at, p.value, payload.price_source, p.signature,
    ...(kes ? [p.usd_price, p.rate, p.rate_day] : []),
    p.receipt?.invoice ?? '', p.receipt?.purpose ?? '', p.receipt ? signedBy(p.receipt.signatures) : '']),
  ['Total', '', '', '', '', '', '', payload.totals.value, '', '']];
  save(fileName('csv'), 'text/csv;charset=utf-8', `﻿${rows.map((r) => r.map(csvCell).join(',')).join('\r\n')}`);
}

// ------------------------------------------------------------------------------------- start
async function start() {
  $('#find').addEventListener('submit', find);
  $('#confirm').addEventListener('submit', create);
  $('#toggle').addEventListener('click', toggleAll);
  $('#receipts').addEventListener('change', readReceipts);
  $('#receipts').addEventListener('paste', () => setTimeout(readReceipts, 0));
  $('#stop').addEventListener('click', () => running?.abort());
  $('#sign').addEventListener('click', sign);
  $('#save-file').addEventListener('click', saveFile);
  $('#save-csv').addEventListener('click', saveCsv);
  $('#print').addEventListener('click', () => (made?.signature ? window.print()
    : showAlert('Sign your statement first. Then you can save it as a PDF.')));
  document.querySelectorAll('[data-restart]').forEach((b) => b.addEventListener('click', restart));
  $('#preset').addEventListener('change', () => { $('#dates').hidden = $('#preset').value !== 'custom'; });
  $('#first').max = $('#last').max = day(new Date());
  // On a phone, signing only works inside a wallet app's own browser, so say so before any work is done.
  if (/Android|iPhone|iPad|iPod/i.test(navigator.userAgent) && !hasWallet()) {
    $('#open-in').replaceChildren('To sign your statement later, open WalletSlip in your wallet app: ',
      ...walletAppLinks(location.href, location.origin).flatMap(([name, href], i) => [i ? ' or ' : '',
        h('a', { href, rel: 'noopener' }, name)]), '. You can still look up payments here.');
    $('#open-in').hidden = false;
  }
  $('#connect').addEventListener('click', async () => {
    showAlert('');
    try {
      $('#wallet').value = (await connectWallet()).address;
      $('#wallet-hint').textContent = 'Your address was added. WalletSlip cannot move your money.';
    } catch (error) {
      showAlert(error.message);
    }
  });
  try {
    options = await getJson('/api/options', QUICK_WAIT);
    $('#currency').replaceChildren(...Object.entries(options.currencies)
      .map(([code, name]) => h('option', { value: code }, `${name} (${code.toUpperCase()})`)));
    $('#wallet-hint').append(` Supports ${options.assets.map((a) => a.symbol).join(', ')}.`);
    $('#find button[type=submit]').disabled = false;  // a click before this would have reloaded the page
    if (!options.full_history) $('#wallet-hint').append(' Prices go back 365 days.');
  } catch {
    showAlert('Could not load WalletSlip. Please refresh the page.');
    $('#find button[type=submit]').disabled = true;
  }
}

start();
