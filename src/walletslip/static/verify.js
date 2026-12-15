import { $, STATEMENT_WAIT, h, jumpsWithin, money, postJson, renderStatement, senders, showAlert, skipKeepsAddress }
  from './common.js';
import { Checks, fromAddress, linkInPdf, unpack } from './link.js';

const MAX_BYTES = 900_000;
const MAX_PDF_BYTES = 20_000_000;  // a PDF also holds fonts and pictures
const checks = new Checks();  // which check the page shows: a newer file or link replaces an older one
const VERDICTS = {
  verified: ['Verified', 'Every check passed. Please also read what this does not prove, below.'],
  problem: ['Do not rely on this statement', 'At least one check failed. See the details below.'],
  incomplete: ['Not verified', 'At least one check could not be completed, so this statement is not verified.'],
};
const MARKS = { pass: ['✓', 'Passed'], fail: ['✕', 'Failed'], unknown: ['?', 'Not checked'] };

function show(report) {
  const [title, detail] = VERDICTS[report.overall] ?? VERDICTS.incomplete;
  const box = $('#verdict');
  box.className = `verdict ${report.overall in VERDICTS ? report.overall : 'incomplete'}`;
  box.replaceChildren(h('strong', {}, title), h('p', {}, detail));
  $('#checks').replaceChildren(...report.checks.map((check) => {
    const [mark, word] = MARKS[check.status] ?? MARKS.unknown;
    return h('li', { class: check.status in MARKS ? check.status : 'unknown' },
      h('span', { class: 'mark', 'aria-hidden': 'true' }, mark),
      h('div', {}, h('strong', {}, `${check.name}: ${word}`), h('p', {}, check.detail)));
  }));
  $('#by-sender').replaceChildren(...report.by_sender.map((row) => h('li', {},
    h('span', {}, senders(row.senders)),
    h('strong', {}, `${money(row.value, report.payload.currency)} in ${row.count} `
      + `${row.count === 1 ? 'payment' : 'payments'}`))));
  const approval = report.checks.find((check) => check.name === 'Wallet approval')?.status;
  renderStatement($('#statement'), report.payload, { fingerprint: report.fingerprint,
    signed: { pass: 'Yes, checked', fail: 'No: the signature does not match' }[approval] ?? 'No' });
  $('#report').hidden = false;
  box.focus();
}

function clear() {
  showAlert('');
  $('#report').hidden = true;
  $('#working').hidden = true;
}

// A new file or link replaces whatever was being checked: its answer, when it comes, is dropped.
function begin(fromLink) {
  const mine = checks.start(fromLink);
  clear();
  return mine;
}

async function check(file) {
  if (!file) return;
  const mine = begin(false);
  // The address must not keep a link's statement while a file is shown: reloading or sharing it would bring that back.
  if (fromAddress(location.hash)) history.replaceState(null, '', location.pathname + location.search);
  // The PDF of a signed statement holds its check link: check the statement in that link, as a click on it would.
  if (/\.pdf$/i.test(file.name) || file.type === 'application/pdf') {
    if (file.size > MAX_PDF_BYTES) return showAlert('That PDF is too big to be a WalletSlip statement.');
    const text = new TextDecoder('latin1').decode(await file.arrayBuffer());
    if (!checks.current(mine)) return;
    if (!text.startsWith('%PDF')) return showAlert('That file is not a PDF.');
    const packed = linkInPdf(text);
    if (!packed) {
      return showAlert('This PDF has no check link. Only the PDF of a signed statement has one. Ask for that PDF, or '
        + 'for the file that ends in .json.');
    }
    let statement;
    try {
      statement = await unpack(packed);
    } catch (error) {
      if (checks.current(mine)) showAlert(error.message);
      return;
    }
    if (checks.current(mine)) await checkStatement(statement, mine);
    return;
  }
  if (file.size > MAX_BYTES) return showAlert('That file is too big to be a WalletSlip statement.');
  let document;
  try {
    document = JSON.parse(await file.text());
  } catch {
    if (checks.current(mine)) {
      showAlert('That is not a WalletSlip file. Choose the statement\'s PDF, or the file that ends in .json.');
    }
    return;
  }
  if (checks.current(mine)) await checkStatement(document, mine);
}

async function checkStatement(statement, mine) {
  $('#working').hidden = false;
  try {
    const report = await postJson('/api/verify', statement, STATEMENT_WAIT);
    if (checks.current(mine)) show(report);
  } catch (error) {
    if (checks.current(mine)) showAlert(error.message);
  } finally {
    if (checks.current(mine)) $('#working').hidden = true;
  }
}

// Opened from a check link: the statement is after the "#", so check it straight away. When the address stops holding
// a statement (Back, or the address edited), the link's check ends with it; a jump within the page changes nothing.
async function checkLinked() {
  const packed = fromAddress(location.hash);
  if (!packed) {
    if (!jumpsWithin(location.hash) && checks.unlink()) clear();
    return;
  }
  const mine = begin(true);
  let statement;
  try {
    statement = await unpack(packed);
  } catch (error) {
    if (checks.current(mine)) showAlert(error.message);
    return;
  }
  if (checks.current(mine)) await checkStatement(statement, mine);
}

const drop = $('#drop');
$('#file').addEventListener('change', async (event) => {
  await check(event.target.files[0]);
  event.target.value = '';  // so the same file can be chosen again
});
for (const name of ['dragover', 'dragleave', 'drop']) {
  drop.addEventListener(name, (event) => {
    event.preventDefault();
    drop.classList.toggle('over', name === 'dragover');
    if (name === 'drop') check(event.dataTransfer.files[0]);
  });
}
skipKeepsAddress();
checkLinked();
window.addEventListener('hashchange', checkLinked);
