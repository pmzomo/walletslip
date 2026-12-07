// QR codes for receipt links, drawn in the browser so that nothing after the "#" ever reaches a server.
//
// Written from the QR code standard (ISO/IEC 18004): byte mode, versions 1 to 40, and the mask with the lowest penalty.
// tests/js/qr.test.mjs checks it module for module against codes made by the python "qrcode" library.

// Error correction codewords per block, and the number of blocks, for each version (index 0 is unused).
const ECC_PER_BLOCK = {
  L: [-1, 7, 10, 15, 20, 26, 18, 20, 24, 30, 18, 20, 24, 26, 30, 22, 24, 28, 30, 28, 28, 28, 28, 30, 30, 26, 28, 30,
    30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30],
  M: [-1, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24, 24, 28, 28, 26, 26, 26, 26, 28, 28, 28, 28, 28, 28,
    28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28],
  Q: [-1, 13, 22, 18, 26, 18, 24, 18, 22, 20, 24, 28, 26, 24, 20, 30, 24, 28, 28, 26, 30, 28, 30, 30, 30, 30, 28, 30,
    30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30],
  H: [-1, 17, 28, 22, 16, 22, 28, 26, 26, 24, 28, 24, 28, 22, 24, 24, 30, 28, 28, 26, 28, 30, 24, 30, 30, 30, 30, 30,
    30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30],
};
const BLOCKS = {
  L: [-1, 1, 1, 1, 1, 1, 2, 2, 2, 2, 4, 4, 4, 4, 4, 6, 6, 6, 6, 7, 8, 8, 9, 9, 10, 12, 12, 12, 13, 14, 15, 16, 17, 18,
    19, 19, 20, 21, 22, 24, 25],
  M: [-1, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10, 10, 11, 13, 14, 16, 17, 17, 18, 20, 21, 23, 25, 26, 28, 29, 31,
    33, 35, 37, 38, 40, 43, 45, 47, 49],
  Q: [-1, 1, 1, 2, 2, 4, 4, 6, 6, 8, 8, 8, 10, 12, 16, 12, 17, 16, 18, 21, 20, 23, 23, 25, 27, 29, 34, 34, 35, 38, 40,
    43, 45, 48, 51, 53, 56, 59, 62, 65, 68],
  H: [-1, 1, 1, 2, 4, 4, 4, 5, 6, 8, 8, 11, 11, 16, 16, 18, 16, 19, 21, 25, 25, 25, 34, 30, 32, 35, 37, 40, 42, 45, 48,
    51, 54, 57, 60, 63, 66, 70, 74, 77, 81],
};
const FORMAT = { L: 1, M: 0, Q: 3, H: 2 };  // the two bits that name the error correction level

const bit = (value, index) => ((value >>> index) & 1) !== 0;

// Every module that holds data, error correction or remainder bits, for a version.
export function rawModules(version) {
  let result = (16 * version + 128) * version + 64;
  if (version >= 2) {
    const align = Math.floor(version / 7) + 2;
    result -= (25 * align - 10) * align - 55;
    if (version >= 7) result -= 36;
  }
  return result;
}

export const dataCodewords = (version, level) => Math.floor(rawModules(version) / 8)
  - ECC_PER_BLOCK[level][version] * BLOCKS[level][version];

// ------------------------------------------------------------------------------------- error correction (GF(256))
function multiply(x, y) {
  let z = 0;
  for (let i = 7; i >= 0; i--) {
    z = (z << 1) ^ ((z >>> 7) * 0x11d);
    z ^= ((y >>> i) & 1) * x;
  }
  return z;
}

function divisor(degree) {
  const result = new Array(degree - 1).fill(0);
  result.push(1);
  let root = 1;
  for (let i = 0; i < degree; i++) {
    for (let j = 0; j < result.length; j++) {
      result[j] = multiply(result[j], root);
      if (j + 1 < result.length) result[j] ^= result[j + 1];
    }
    root = multiply(root, 0x02);
  }
  return result;
}

function remainder(data, by) {
  const result = by.map(() => 0);
  for (const byte of data) {
    const factor = byte ^ result.shift();
    result.push(0);
    by.forEach((coefficient, i) => { result[i] ^= multiply(coefficient, factor); });
  }
  return result;
}

// Split into blocks, add each block's error correction, and interleave them.
function withCorrection(data, version, level) {
  const count = BLOCKS[level][version];
  const eccLength = ECC_PER_BLOCK[level][version];
  const raw = Math.floor(rawModules(version) / 8);
  const short = count - (raw % count);
  const shortLength = Math.floor(raw / count);
  const by = divisor(eccLength);
  const blocks = [];
  for (let i = 0, at = 0; i < count; i++) {
    const part = data.slice(at, at + shortLength - eccLength + (i < short ? 0 : 1));
    at += part.length;
    const ecc = remainder(part, by);
    if (i < short) part.push(0);
    blocks.push(part.concat(ecc));
  }
  const result = [];
  for (let i = 0; i < blocks[0].length; i++) {
    blocks.forEach((block, j) => {
      if (i !== shortLength - eccLength || j >= short) result.push(block[i]);
    });
  }
  return result;
}

// ------------------------------------------------------------------------------------- the data
function codewords(bytes, version, level) {
  const capacity = dataCodewords(version, level) * 8;
  const bits = [];
  const push = (value, length) => { for (let i = length - 1; i >= 0; i--) bits.push((value >>> i) & 1); };
  push(0b0100, 4);  // byte mode
  push(bytes.length, version < 10 ? 8 : 16);
  bytes.forEach((byte) => push(byte, 8));
  push(0, Math.min(4, capacity - bits.length));
  push(0, (8 - (bits.length % 8)) % 8);
  for (let pad = 0xec; bits.length < capacity; pad ^= 0xec ^ 0x11) push(pad, 8);
  const result = [];
  for (let i = 0; i < bits.length; i += 8) result.push(bits.slice(i, i + 8).reduce((a, b) => (a << 1) | b, 0));
  return result;
}

export function smallestVersion(length, level) {
  for (let version = 1; version <= 40; version++) {
    if (4 + (version < 10 ? 8 : 16) + length * 8 <= dataCodewords(version, level) * 8) return version;
  }
  throw new Error('This link is too long for a QR code.');
}

// ------------------------------------------------------------------------------------- the symbol
class Symbol {
  constructor(version, level) {
    this.version = version;
    this.level = level;
    this.size = version * 4 + 17;
    this.dark = Array.from({ length: this.size }, () => new Array(this.size).fill(false));
    this.fixed = Array.from({ length: this.size }, () => new Array(this.size).fill(false));
  }

  set(x, y, dark) {
    this.dark[y][x] = dark;
    this.fixed[y][x] = true;
  }

  patterns() {
    const { size } = this;
    for (let i = 0; i < size; i++) {
      this.set(6, i, i % 2 === 0);
      this.set(i, 6, i % 2 === 0);
    }
    for (const [x, y] of [[3, 3], [size - 4, 3], [3, size - 4]]) {
      for (let dy = -4; dy <= 4; dy++) {
        for (let dx = -4; dx <= 4; dx++) {
          const distance = Math.max(Math.abs(dx), Math.abs(dy));
          if (x + dx >= 0 && x + dx < size && y + dy >= 0 && y + dy < size) {
            this.set(x + dx, y + dy, distance !== 2 && distance !== 4);
          }
        }
      }
    }
    const places = this.alignments();
    places.forEach((a, i) => places.forEach((b, j) => {
      const corner = (i === 0 && j === 0) || (i === 0 && j === places.length - 1) || (i === places.length - 1 && j === 0);
      if (corner) return;
      for (let dy = -2; dy <= 2; dy++) {
        for (let dx = -2; dx <= 2; dx++) this.set(a + dx, b + dy, Math.max(Math.abs(dx), Math.abs(dy)) !== 1);
      }
    }));
    this.format(0);  // reserved now, written for real once the mask is chosen
    this.versionBits();
  }

  alignments() {
    if (this.version === 1) return [];
    const count = Math.floor(this.version / 7) + 2;
    const step = Math.floor((this.version * 8 + count * 3 + 5) / (count * 4 - 4)) * 2;
    const result = [6];
    for (let place = this.size - 7; result.length < count; place -= step) result.splice(1, 0, place);
    return result;
  }

  format(mask) {
    const data = (FORMAT[this.level] << 3) | mask;
    let rest = data;
    for (let i = 0; i < 10; i++) rest = (rest << 1) ^ ((rest >>> 9) * 0x537);
    const bits = ((data << 10) | rest) ^ 0x5412;
    const { size } = this;
    for (let i = 0; i <= 5; i++) this.set(8, i, bit(bits, i));
    this.set(8, 7, bit(bits, 6));
    this.set(8, 8, bit(bits, 7));
    this.set(7, 8, bit(bits, 8));
    for (let i = 9; i < 15; i++) this.set(14 - i, 8, bit(bits, i));
    for (let i = 0; i < 8; i++) this.set(size - 1 - i, 8, bit(bits, i));
    for (let i = 8; i < 15; i++) this.set(8, size - 15 + i, bit(bits, i));
    this.set(8, size - 8, true);
  }

  versionBits() {
    if (this.version < 7) return;
    let rest = this.version;
    for (let i = 0; i < 12; i++) rest = (rest << 1) ^ ((rest >>> 11) * 0x1f25);
    const bits = (this.version << 12) | rest;
    for (let i = 0; i < 18; i++) {
      const a = this.size - 11 + (i % 3);
      const b = Math.floor(i / 3);
      this.set(a, b, bit(bits, i));
      this.set(b, a, bit(bits, i));
    }
  }

  place(data) {
    const { size } = this;
    let i = 0;
    for (let right = size - 1; right >= 1; right -= 2) {
      if (right === 6) right = 5;
      for (let step = 0; step < size; step++) {
        for (let j = 0; j < 2; j++) {
          const x = right - j;
          const y = ((right + 1) & 2) === 0 ? size - 1 - step : step;
          if (!this.fixed[y][x] && i < data.length * 8) {
            this.dark[y][x] = bit(data[i >>> 3], 7 - (i & 7));
            i += 1;
          }
        }
      }
    }
  }

  mask(number) {
    const rules = [
      (x, y) => (x + y) % 2 === 0, (x, y) => y % 2 === 0, (x) => x % 3 === 0, (x, y) => (x + y) % 3 === 0,
      (x, y) => (Math.floor(x / 3) + Math.floor(y / 2)) % 2 === 0, (x, y) => ((x * y) % 2) + ((x * y) % 3) === 0,
      (x, y) => (((x * y) % 2) + ((x * y) % 3)) % 2 === 0, (x, y) => (((x + y) % 2) + ((x * y) % 3)) % 2 === 0,
    ];
    for (let y = 0; y < this.size; y++) {
      for (let x = 0; x < this.size; x++) {
        if (!this.fixed[y][x] && rules[number](x, y)) this.dark[y][x] = !this.dark[y][x];
      }
    }
  }

  // The standard's penalty: long runs, 2x2 blocks, patterns that look like the corner squares, and imbalance.
  penalty() {
    const { size, dark } = this;
    let result = 0;
    const lines = (get) => {
      for (let a = 0; a < size; a++) {
        let colour = false;
        let run = 0;
        const history = [0, 0, 0, 0, 0, 0, 0];
        for (let b = 0; b < size; b++) {
          if (get(a, b) === colour) {
            run += 1;
            if (run === 5) result += 3;
            else if (run > 5) result += 1;
          } else {
            remember(history, run);
            if (!colour) result += finders(history) * 40;
            colour = get(a, b);
            run = 1;
          }
        }
        if (colour) {
          remember(history, run);
          run = 0;
        }
        remember(history, run + size);
        result += finders(history) * 40;
      }
    };
    const remember = (history, run) => {
      history.pop();
      history.unshift(history[0] === 0 ? run + size : run);
    };
    const finders = (history) => {
      const n = history[1];
      const core = n > 0 && history[2] === n && history[3] === n * 3 && history[4] === n && history[5] === n;
      return (core && history[0] >= n * 4 && history[6] >= n ? 1 : 0)
        + (core && history[6] >= n * 4 && history[0] >= n ? 1 : 0);
    };
    lines((y, x) => dark[y][x]);
    lines((x, y) => dark[y][x]);
    for (let y = 0; y < size - 1; y++) {
      for (let x = 0; x < size - 1; x++) {
        const c = dark[y][x];
        if (c === dark[y][x + 1] && c === dark[y + 1][x] && c === dark[y + 1][x + 1]) result += 3;
      }
    }
    const count = dark.reduce((sum, row) => sum + row.filter(Boolean).length, 0);
    const total = size * size;
    result += (Math.ceil(Math.abs(count * 20 - total * 10) / total) - 1) * 10;
    return result;
  }
}

// The modules of the QR code for `text`, row by row, without the quiet zone around it.
export function qrMatrix(text, { level = 'M', mask = -1, version = 0 } = {}) {
  if (!(level in FORMAT)) throw new Error('Unknown error correction level.');
  const bytes = [...new TextEncoder().encode(text)];
  const chosen = version || smallestVersion(bytes.length, level);
  if (chosen < smallestVersion(bytes.length, level)) throw new Error('This link is too long for that version.');
  const symbol = new Symbol(chosen, level);
  symbol.patterns();
  symbol.place(withCorrection(codewords(bytes, chosen, level), chosen, level));
  let best = mask;
  if (best < 0) {
    let lowest = Infinity;
    for (let number = 0; number < 8; number++) {
      symbol.mask(number);
      symbol.format(number);
      const score = symbol.penalty();
      if (score < lowest) {
        lowest = score;
        best = number;
      }
      symbol.mask(number);  // masking twice undoes it
    }
  }
  symbol.mask(best);
  symbol.format(best);
  return { version: chosen, mask: best, size: symbol.size, modules: symbol.dark };
}

// One SVG path for all the dark modules, with a quiet zone of 4 modules.
export function qrPath(modules) {
  let path = '';
  modules.forEach((row, y) => row.forEach((on, x) => {
    if (on) path += `M${x + 4} ${y + 4}h1v1h-1z`;
  }));
  return path;
}

// The QR code as an SVG element, for the page and for printing.
export function qrSvg(text, label) {
  const { size, modules } = qrMatrix(text);
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  const total = size + 8;
  for (const [key, value] of Object.entries({ viewBox: `0 0 ${total} ${total}`, role: 'img', 'aria-label': label,
    'shape-rendering': 'crispEdges', class: 'qr' })) svg.setAttribute(key, value);
  const back = document.createElementNS(ns, 'rect');
  for (const [key, value] of Object.entries({ width: total, height: total, fill: '#fff' })) back.setAttribute(key, value);
  const marks = document.createElementNS(ns, 'path');
  marks.setAttribute('d', qrPath(modules));
  marks.setAttribute('fill', '#000');
  svg.append(back, marks);
  return svg;
}
