'use strict';
// Shared report serialisation for the Node targets. Parsing stays per-target.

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
    target: opts.target,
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
