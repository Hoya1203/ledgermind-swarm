/* Browser-side mirror of app/agents/parsing.py + parser_agent.py.
   Pure functions, no dependencies. Verified against the Python engine by the
   parity self-check in app.js. */

export const MINOR_DECIMALS = { KRW: 0, JPY: 0, USD: 2, EUR: 2, GBP: 2 };

const LEGAL_SUFFIXES = new Set([
  "gmbh", "mbh", "ag", "ltd", "limited", "inc", "incorporated", "llc", "llp",
  "co", "corp", "corporation", "plc", "bv", "nv", "sa", "sas", "sarl", "srl",
  "spa", "kk", "ou", "oy", "ab", "as", "pte", "pty", "kg", "se",
]);

const CATEGORY_KEYWORDS = [
  ["freight", ["freight", "shipping", "logistics", "carrier", "haulage", "container"]],
  ["software", ["saas", "software", "cloud", "license", "licence", "subscription", "hosting"]],
  ["utilities", ["energy", "power", "electricity", "gas", "utility"]],
  ["materials", ["metals", "steel", "aluminium", "aluminum", "copper", "raw material"]],
  ["professional_services", ["consult", "analytics", "advisory", "audit fee", "legal"]],
  ["payroll", ["payroll", "salary", "wages", "benefits"]],
  ["tax", ["vat", "tax", "duty", "withholding"]],
  ["refund", ["refund", "credit note", "reimbursement", "rebate"]],
];

const MONTHS = { jan: 1, feb: 2, mar: 3, apr: 4, may: 5, jun: 6, jul: 7, aug: 8, sep: 9, sept: 9, oct: 10, nov: 11, dec: 12 };

export const FIELD_ALIASES = {
  counterparty: ["vendor", "supplier", "payee", "beneficiary", "counterparty", "from", "merchant"],
  reference: ["invoice", "invoice_no", "invoice_number", "invoice_ref", "invoice_id", "ref", "reference", "po", "document"],
  amount: ["total", "amount", "gross", "value", "due", "total_due", "net"],
  currency: ["currency", "ccy"],
  date: ["date", "issued", "invoice_date", "due_date", "value_date", "booked"],
};

export function fold(text) {
  return String(text).normalize("NFKC").replace(/\s+/g, " ").trim();
}

export function normalizeCounterparty(name) {
  let raw = fold(name).toLowerCase().replace(/&/g, " and ");
  raw = raw.replace(/([a-z])\.(?=[a-z])/g, "$1");
  raw = raw.replace(/[^\w\s.-]/gu, " ");
  raw = raw.replace(/\./g, " ");
  const tokens = raw.split(/\s+/).filter(Boolean).filter((t) => !LEGAL_SUFFIXES.has(t) && t !== "the" && t !== "and");
  return tokens.join(" ") || fold(name).toLowerCase();
}

export function parseAmount(text) {
  let raw = fold(text).replace(/\b(krw|usd|eur|jpy|gbp)\b/gi, "").replace(/[₩$€¥£]/g, "").replace(/원/g, "").trim();
  const match = raw.match(/-?\d[\d.,' ]*\d|-?\d/);
  if (!match) return { value: null, ambiguous: false };
  let token = match[0].replace(/ /g, "").replace(/'/g, "");
  const hasComma = token.includes(",");
  const hasDot = token.includes(".");
  let ambiguous = false;
  if (hasComma && hasDot) {
    if (token.lastIndexOf(",") > token.lastIndexOf(".")) {
      token = token.replace(/\./g, "").replace(/,/g, ".");
      ambiguous = true;
    } else {
      token = token.replace(/,/g, "");
    }
  } else if (hasComma) {
    const parts = token.split(",");
    if (parts.length === 2 && parts[1].length === 2) {
      token = token.replace(/,/g, ".");
      ambiguous = true;
    } else {
      token = token.replace(/,/g, "");
    }
  } else if (hasDot) {
    const parts = token.split(".");
    if (parts.length > 2) {
      token = token.replace(/\./g, "");
      ambiguous = true;
    }
  }
  const value = Number(token);
  if (!Number.isFinite(value)) return { value: null, ambiguous };
  return { value, ambiguous };
}

export function parseCurrency(text) {
  const upper = fold(text).toUpperCase();
  const aliases = [["US$", "USD"], ["DOLLARS", "USD"], ["DOLLAR", "USD"], ["EUROS", "EUR"], ["EURO", "EUR"],
    ["STERLING", "GBP"], ["POUND", "GBP"], ["WON", "KRW"], ["YEN", "JPY"], ["₩", "KRW"], ["원", "KRW"],
    ["$", "USD"], ["€", "EUR"], ["¥", "JPY"], ["£", "GBP"]];
  for (const [alias, code] of aliases) if (upper.includes(alias)) return code;
  for (const code of ["KRW", "USD", "EUR", "JPY", "GBP"]) {
    if (new RegExp(`\\b${code}\\b`).test(upper)) return code;
  }
  return null;
}

function iso(y, m, d) {
  if (m < 1 || m > 12 || d < 1 || d > 31) return null;
  const dt = new Date(Date.UTC(y, m - 1, d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== m - 1 || dt.getUTCDate() !== d) return null;
  return dt.toISOString().slice(0, 10);
}

export function parseDate(text, fallback) {
  const raw = fold(text);
  let m = raw.match(/\b(20\d{2})-(\d{1,2})-(\d{1,2})\b/);
  if (m) return { date: iso(+m[1], +m[2], +m[3]), ambiguous: false };
  m = raw.match(/\b(20\d{2})\.(\d{1,2})\.(\d{1,2})\b/);
  if (m) return { date: iso(+m[1], +m[2], +m[3]), ambiguous: false };
  m = raw.match(/\b(\d{1,2})?\s*([A-Za-z]{3,9})\.?\s*(\d{1,2})?,?\s*(20\d{2})\b/);
  if (m && MONTHS[m[2].toLowerCase().slice(0, 3)] !== undefined) {
    const month = MONTHS[m[2].toLowerCase().slice(0, 3)];
    const day = m[1] ? +m[1] : m[3] ? +m[3] : 1;
    const value = iso(+m[4], month, day);
    if (value) return { date: value, ambiguous: false };
  }
  m = raw.match(/\b(\d{1,2})\/(\d{1,2})\/(20\d{2})\b/);
  if (m) {
    const a = +m[1];
    const b = +m[2];
    const year = +m[3];
    if (a > 12 && b <= 12) return { date: iso(year, b, a), ambiguous: false };
    if (b > 12 && a <= 12) return { date: iso(year, a, b), ambiguous: false };
    return { date: iso(year, b, a), ambiguous: true };
  }
  return { date: fallback, ambiguous: true };
}

export function detectFormat(body) {
  const stripped = String(body).trim();
  if (stripped.startsWith("{") || stripped.startsWith("[")) return "json";
  const lines = stripped.split("\n").filter((l) => l.trim());
  if (!lines.length) return "empty";
  const pipeLines = lines.filter((l) => (l.match(/\|/g) || []).length >= 3).length;
  if (pipeLines >= 2 || (lines.length === 1 && (lines[0].match(/\|/g) || []).length >= 3)) return "pipe";
  const header = lines[0].toLowerCase();
  if (lines[0].includes(",") && /amount|vendor|date|invoice/.test(header)) return "csv";
  return "keyvalue";
}

export function splitDocuments(raw) {
  const text = String(raw).trim();
  if (!/^(-{3,}|={3,})$/m.test(text)) return text ? [text] : [];
  return text.split(/^\s*(?:-{3,}|={3,})\s*$/m).map((p) => p.trim()).filter(Boolean);
}

export function guessCategory(text) {
  const blob = fold(text).toLowerCase();
  for (const [category, words] of CATEGORY_KEYWORDS) if (words.some((w) => blob.includes(w))) return category;
  return "general";
}

export function decimals(currency) {
  return MINOR_DECIMALS[currency] ?? 2;
}

export function toMinor(amount, currency) {
  return Math.round(Number(amount) * 10 ** decimals(currency));
}

export function fromMinor(minor, currency) {
  return minor / 10 ** decimals(currency);
}

export function convertToBase(minor, currency, rate) {
  return Math.round(fromMinor(minor, currency) * rate);
}

export function formatMoney(minor, currency) {
  const d = decimals(currency);
  return `${fromMinor(minor, currency).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d })} ${currency}`;
}

/* ------------------------------------------------------------------ sha256 */
const K = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
]);

function rotr(x, n) {
  return (x >>> n) | (x << (32 - n));
}

export function sha256(message) {
  const bytes = new TextEncoder().encode(message);
  const bitLen = bytes.length * 8;
  const withPad = new Uint8Array(((bytes.length + 9 + 63) >> 6) << 6);
  withPad.set(bytes);
  withPad[bytes.length] = 0x80;
  const view = new DataView(withPad.buffer);
  view.setUint32(withPad.length - 8, Math.floor(bitLen / 0x100000000));
  view.setUint32(withPad.length - 4, bitLen >>> 0);
  const H = new Uint32Array([0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19]);
  const w = new Uint32Array(64);
  for (let offset = 0; offset < withPad.length; offset += 64) {
    for (let i = 0; i < 16; i++) w[i] = view.getUint32(offset + i * 4);
    for (let i = 16; i < 64; i++) {
      const s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3);
      const s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }
    let [a, b, c, d, e, f, g, h] = H;
    for (let i = 0; i < 64; i++) {
      const S1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
      const ch = (e & f) ^ (~e & g);
      const t1 = (h + S1 + ch + K[i] + w[i]) >>> 0;
      const S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const t2 = (S0 + maj) >>> 0;
      h = g; g = f; f = e; e = (d + t1) >>> 0;
      d = c; c = b; b = a; a = (t1 + t2) >>> 0;
    }
    H[0] = (H[0] + a) >>> 0; H[1] = (H[1] + b) >>> 0; H[2] = (H[2] + c) >>> 0; H[3] = (H[3] + d) >>> 0;
    H[4] = (H[4] + e) >>> 0; H[5] = (H[5] + f) >>> 0; H[6] = (H[6] + g) >>> 0; H[7] = (H[7] + h) >>> 0;
  }
  return Array.from(H).map((x) => x.toString(16).padStart(8, "0")).join("");
}

export function stableId(prefix, ...parts) {
  return `${prefix}_${sha256(parts.map(String).join("|")).slice(0, 10)}`;
}

/* difflib.SequenceMatcher.ratio() equivalent: 2*LCS/(len(a)+len(b)). */
function similarity(a, b) {
  if (a === b) return 1;
  const m = a.length;
  const n = b.length;
  if (!m || !n) return 0;
  let prev = new Array(n + 1).fill(0);
  for (let i = 1; i <= m; i++) {
    const cur = [0];
    for (let j = 1; j <= n; j++) {
      cur[j] = a[i - 1] === b[j - 1] ? prev[j - 1] + 1 : Math.max(prev[j], cur[j - 1]);
    }
    prev = cur;
  }
  return (2 * prev[n]) / (m + n);
}

export function matchEntity(key, registry) {
  const normalized = normalizeCounterparty(key);
  const table = Object.entries(registry || {}).map(([k, v]) => [normalizeCounterparty(k), v]);
  if (!table.length) return { entityId: null, score: 0 };
  for (const [k, v] of table) if (k === normalized) return { entityId: v.entity_id, score: 1 };
  let best = null;
  let bestScore = 0;
  const keyTokens = new Set(normalized.split(" "));
  for (const [k, v] of table) {
    const candTokens = new Set(k.split(" "));
    if (!keyTokens.size || !candTokens.size) continue;
    const inter = [...keyTokens].filter((t) => candTokens.has(t)).length;
    const union = new Set([...keyTokens, ...candTokens]).size;
    const jaccard = inter / union;
    const score = Math.max(similarity(normalized, k), jaccard);
    if (score > bestScore) { bestScore = score; best = v; }
  }
  if (best && bestScore >= 0.94) return { entityId: best.entity_id, score: Number(bestScore.toFixed(3)) };
  return { entityId: null, score: Number(bestScore.toFixed(3)) };
}

export function nameScore(a, b) {
  const x = normalizeCounterparty(a);
  const y = normalizeCounterparty(b);
  if (x === y) return 1;
  const ta = new Set(x.split(" "));
  const tb = new Set(y.split(" "));
  const inter = [...ta].filter((t) => tb.has(t)).length;
  const union = new Set([...ta, ...tb]).size || 1;
  return Number(Math.max(similarity(x, y), inter / union).toFixed(3));
}
