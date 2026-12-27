'use strict';
// Koa witness: formidable, which is what koa-body wraps and the most-used
// multipart parser in the Koa ecosystem.

const Koa = require('koa');
// formidable v3 exports a named factory, not a default callable.
const { formidable } = require('formidable');
const { field, report, dumps, version, fieldsFromJson, fieldsFromXml,
        bodyKind, JSON_PARSER, XML_PARSER } = require('/lib/report.js');
const { XMLParser } = require('fast-xml-parser');

const PORT = Number(process.env.PORT || 8080);
const WITNESS = 'node-koa';
const app = new Koa();

app.use(async (ctx) => {
  const fields = [];
  let parseError = null;
  let bodyLen = 0;
  // Declared outside the try: the report below names the parser, so a throw
  // must not leave it out of scope.
  const kind = bodyKind(ctx.headers['content-type']);
  let parser = 'formidable';

  try {
    if (kind === 'multipart') {
      const form = formidable({
        multiples: true,
        maxFiles: 100,
        maxFields: 1000,
        maxFileSize: 10 * 1024 * 1024,
        // Keep file parts in memory-ish: formidable always writes to disk, so
        // read the content back rather than reporting a path.
        keepExtensions: false,
      });
      const [flds, files] = await form.parse(ctx.req);
      for (const [name, values] of Object.entries(flds || {})) {
        for (const value of [].concat(values)) {
          fields.push(field(name, value, 'text'));
        }
      }
      const fs = require('fs');
      for (const [name, entries] of Object.entries(files || {})) {
        for (const f of [].concat(entries)) {
          let content = Buffer.alloc(0);
          try {
            content = fs.readFileSync(f.filepath);
          } catch { /* part was never written */ }
          bodyLen += f.size || content.length;
          fields.push(field(name, content, 'file', f.originalFilename));
        }
      }
    } else {
      const chunks = [];
      await new Promise((resolve, reject) => {
        ctx.req.on('data', (c) => chunks.push(c));
        ctx.req.on('end', resolve);
        ctx.req.on('error', reject);
      });
      const raw = Buffer.concat(chunks);
      bodyLen = raw.length;
      if (kind === 'urlencoded') {
        // Node's own querystring parser -- the Koa default path.
        parser = 'node-URLSearchParams';
        const parsed = new URLSearchParams(raw.toString('latin1'));
        for (const [name, value] of parsed) fields.push(field(name, value, 'text'));
      } else if (kind === 'json') {
        parser = JSON_PARSER;
        const [jsonFields, jsonErr] = fieldsFromJson(raw);
        fields.push(...jsonFields);
        if (jsonErr) parseError = jsonErr;
      } else if (kind === 'xml') {
        parser = XML_PARSER;
        const [xmlFields, xmlErr] = fieldsFromXml(raw, XMLParser);
        fields.push(...xmlFields);
        if (xmlErr) parseError = xmlErr;
      }
    }
  } catch (err) {
    parseError = err;
  }

  const doc = report({
    witness: WITNESS,
    framework: 'koa',
    framework_version: version('koa'),
    parser,
    request_id: ctx.headers['x-chimera-id'] || '',
    method: ctx.method,
    path: ctx.path || ctx.url,
    content_type: ctx.headers['content-type'] || null,
    body_len: bodyLen,
    fields,
    parse_error: parseError,
  });

  ctx.status = 200;
  ctx.type = 'application/json';
  ctx.body = dumps(doc);
});

app.on('error', () => { /* already reported in-band */ });
app.listen(PORT, '0.0.0.0');
