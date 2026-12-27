'use strict';
// Shared report serialisation for the Node witnesses. Parsing stays per-witness.

const MAX_VALUE = 4096;

function asText(value) {
  if (value === null || value === undefined) return '';
  // latin1 round-trips every byte; utf8 would replace invalid sequences with
  // U+FFFD and erase exactly the bytes a finding usually turns on.
  if (Buffer.isBuffer(value)) return value.toString('latin1');
  return String(value);
}

function field(name, value, kind = 'text', filename = null) {
  const text = asText(value);
  return {
    name: asText(name),
    value: text.slice(0, MAX_VALUE),
    kind,
    filename: filename === null || filename === undefined ? null : asText(filename),
    value_truncated: text.length > MAX_VALUE,
  };
}

function errorText(err) {
  if (!err) return null;
  if (err instanceof Error) return `${err.name}: ${err.message}`.slice(0, 400);
  return String(err).slice(0, 400);
}

function report(opts) {
  return {
    witness: opts.witness,
    lang: 'node',
    framework: opts.framework,
    framework_version: opts.framework_version || '',
    parser: opts.parser,
    request_id: asText(opts.request_id),
    method: opts.method || '',
    path: opts.path || '',
    content_type: opts.content_type === undefined ? null : opts.content_type,
    body_len: opts.body_len || 0,
    fields: opts.fields || [],
    parse_error: errorText(opts.parse_error),
  };
}

function dumps(doc) {
  // Escape every non-ASCII byte so a parsed field carrying a raw CR or brace
  // cannot confuse the transport's JSON extraction.
  return Buffer.from(
    JSON.stringify(doc).replace(/[\u0080-￿]/g, (c) =>
      '\\u' + c.charCodeAt(0).toString(16).padStart(4, '0')
    ),
    'ascii'
  );
}

function version(pkg) {
  try {
    return require(`${pkg}/package.json`).version;
  } catch {
    return 'unknown';
  }
}

module.exports = { field, report, dumps, asText, version };

// ---------------------------------------------------------------------------
// JSON and XML body extraction.
//
// The XML parser is passed in rather than required here: this file is copied to
// /lib while dependencies install under /app/node_modules, and Node resolves
// `require` from the requiring file's directory upward, so a require here would
// not find it. Passing it in also keeps the choice of parser visible in each
// witness rather than buried in a shared helper.
// ---------------------------------------------------------------------------

const JSON_PARSER = 'node-JSON.parse';
const XML_PARSER = 'fast-xml-parser';

function fieldsFromJson(raw) {
  // JSON.parse builds a plain object. String keys keep insertion order in V8,
  // so member order survives -- but a duplicate name does not: the later wins.
  // RFC 8259 §4 leaves that undefined, so it is a result, not an artefact.
  try {
    const doc = JSON.parse(raw.toString('utf8'));
    const obj = Array.isArray(doc) ? doc[0] : doc;
    if (!obj || typeof obj !== 'object') return [[], null];
    const out = [];
    for (const [name, value] of Object.entries(obj)) {
      out.push(field(name, typeof value === 'object' && value !== null
        ? JSON.stringify(value)
        : String(value), 'text'));
    }
    return [out, null];
  } catch (err) {
    return [[], err];
  }
}

function fieldsFromXml(raw, XMLParser) {
  // Child elements of the document element, in document order: tag is the name,
  // text content the value. Attributes are reported as `tag@attr`, because a
  // parser that folds an attribute into element content is exactly the kind of
  // divergence worth catching.
  try {
    const parser = new XMLParser({
      ignoreAttributes: false,
      attributeNamePrefix: '@',
      preserveOrder: true,
      trimValues: false,
      parseTagValue: false,
      parseAttributeValue: false,
    });
    const tree = parser.parse(raw.toString('utf8'));
    if (!Array.isArray(tree) || tree.length === 0) return [[], null];

    // preserveOrder gives [{tag: [...children], ':@': {attrs}}]. The XML
    // declaration and any DOCTYPE/PI arrive as sibling entries keyed '?xml',
    // '!DOCTYPE' and so on, so the document element is the first entry whose
    // key is a real element name.
    const isElementKey = (k) =>
      k !== ':@' && k !== '#text' && !k.startsWith('?') && !k.startsWith('!');

    const rootEntry = tree.find((e) => Object.keys(e).some(isElementKey));
    if (!rootEntry) return [[], null];
    const rootTag = Object.keys(rootEntry).find(isElementKey);
    const children = rootEntry[rootTag];
    if (!Array.isArray(children)) return [[], null];

    const out = [];
    for (const child of children) {
      const tag = Object.keys(child).find(isElementKey);
      if (!tag) continue;
      const kids = child[tag];
      let text = '';
      if (Array.isArray(kids)) {
        for (const k of kids) if (k['#text'] !== undefined) text += String(k['#text']);
      }
      out.push(field(tag, text, 'text'));
      const attrs = child[':@'] || {};
      for (const [attr, value] of Object.entries(attrs)) {
        out.push(field(`${tag}@${attr.replace(/^@/, '')}`, String(value), 'text'));
      }
    }
    return [out, null];
  } catch (err) {
    return [[], err];
  }
}

function bodyKind(contentType) {
  const ct = String(contentType || '').toLowerCase();
  if (ct.includes('multipart/')) return 'multipart';
  if (ct.includes('urlencoded')) return 'urlencoded';
  if (ct.includes('json')) return 'json';
  if (ct.includes('xml')) return 'xml';
  return 'other';
}

module.exports.fieldsFromJson = fieldsFromJson;
module.exports.fieldsFromXml = fieldsFromXml;
module.exports.bodyKind = bodyKind;
module.exports.JSON_PARSER = JSON_PARSER;
module.exports.XML_PARSER = XML_PARSER;
