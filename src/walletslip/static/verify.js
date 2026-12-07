import { $, STATEMENT_WAIT, h, money, postJson, renderStatement, senders, showAlert } from './common.js';
import { fromAddress, unpack } from './link.js';

const MAX_BYTES = 900_000;
let checking = 0;  // which check is the latest: a newer file or link replaces an older one, whose answer is dropped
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

// A new file or link replaces whatever was being checked: its answer, when it comes, is dropped.
function begin() {
  checking += 1;
  showAlert('');
  $('#report').hidden = true;
  $('#working').hidden = true;
  return checking;
}

async function check(file) {
  if (!file) return;
  const mine = begin();
  if (file.size > MAX_BYTES) return showAlert('That file is too big to be a WalletSlip statement.');
  let document;
  try {
    document = JSON.parse(await file.text());
  } catch {
    if (mine === checking) showAlert('That is not a WalletSlip file. Ask for the file that ends in .json, not the PDF.');
    return;
  }
  if (mine === checking) await checkStatement(document, mine);
}

async function checkStatement(statement, mine) {
  $('#working').hidden = false;
  try {
    const report = await postJson('/api/verify', statement, STATEMENT_WAIT);
    if (mine === checking) show(report);
  } catch (error) {
    if (mine === checking) showAlert(error.message);
  } finally {
    if (mine === checking) $('#working').hidden = true;
  }
}

// Opened from a check link: the statement is after the "#", so check it straight away.
async function checkLinked() {
  const packed = fromAddress(location.hash);
  if (!packed) return;
  const mine = begin();
  let statement;
  try {
    statement = await unpack(packed);
  } catch (error) {
    if (mine === checking) showAlert(error.message);
    return;
  }
  if (mine === checking) await checkStatement(statement, mine);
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
checkLinked();
window.addEventListener('hashchange', checkLinked);
