// The QR encoder, checked module for module against codes made by the python "qrcode" library (version 8.2), with the
// same text, error correction level, version and mask. qr-reference.json keeps a SHA-256 of each code's modules.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import { dataCodewords, qrMatrix, qrPath, smallestVersion } from '../../src/walletslip/static/qr.js';

const reference = JSON.parse(readFileSync(new URL('./qr-reference.json', import.meta.url), 'utf8'));
const rows = (modules) => modules.map((row) => row.map((on) => (on ? '1' : '0')).join(''));
const sha256 = (modules) => createHash('sha256').update(rows(modules).join('\n')).digest('hex');

test('every module matches the python qrcode library, for every level and mask', () => {
  assert.ok(reference.cases.length >= 60);
  for (const c of reference.cases) {
    const made = qrMatrix(c.text, { level: c.level, mask: c.mask });
    const name = `${c.level}, version ${c.version}, mask ${c.mask}, "${c.text.slice(0, 16)}"`;
    assert.equal(made.version, c.version, `${name}: the smallest version`);
    assert.equal(made.size, c.size, name);
    if (c.rows) assert.deepEqual(rows(made.modules), c.rows, name);
    assert.equal(sha256(made.modules), c.sha256, name);
  }
});

test('the mask with the lowest penalty makes the same code as forcing that mask', () => {
  const text = reference.cases.find((c) => c.version === 15).text;
  const chosen = qrMatrix(text);
  assert.ok(chosen.mask >= 0 && chosen.mask <= 7);
  assert.deepEqual(chosen.modules, qrMatrix(text, { mask: chosen.mask }).modules);
});

test('capacities follow the standard', () => {
  assert.deepEqual(['L', 'M', 'Q', 'H'].map((level) => dataCodewords(1, level)), [19, 16, 13, 9]);
  assert.equal(dataCodewords(10, 'M'), 216);
  assert.equal(dataCodewords(40, 'L'), 2956);
  assert.equal(dataCodewords(40, 'H'), 1276);
  assert.equal(smallestVersion(2331, 'M'), 40);
  assert.throws(() => smallestVersion(2332, 'M'), /too long/);
  assert.throws(() => qrMatrix('x', { level: 'X' }), /Unknown/);
});

test('the drawing keeps a quiet zone of four modules', () => {
  assert.equal(qrPath([[true, false], [false, true]]), 'M4 4h1v1h-1zM5 5h1v1h-1z');
});
