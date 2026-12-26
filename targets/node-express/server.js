'use strict';
// Express target: body-parser for urlencoded/json, busboy (via multer) for
// multipart. This is the stack an Express app actually ships with.

const express = require('express');
const multer = require('multer');
const bodyParser = require('body-parser');
const { field, report, dumps, version } = require('/lib/report.js');

const PORT = Number(process.env.PORT || 8080);
const TARGET = 'node-express';
const app = express();

// In-memory storage: a disk-backed upload would make parser behaviour depend
// on the container filesystem.
const upload = multer({ storage: multer.memoryStorage() });

// Capture the raw body length before any parser consumes the stream.
app.use((req, res, next) => {
  let len = 0;
  req.on('data', (c) => { len += c.length; });
  req.rawLen = () => len;
  next();
});

function respond(req, res, fields, parseError) {
  const doc = report({
    target: TARGET,
    framework: 'express',
    framework_version: version('express'),
    parser: 'busboy+body-parser',
    request_id: req.headers['x-chimera-id'] || '',
    method: req.method,
    path: req.path || req.url,
    content_type: req.headers['content-type'] || null,
    body_len: typeof req.rawLen === 'function' ? req.rawLen() : 0,
    fields,
    parse_error: parseError,
  });
  res.status(200).type('application/json').send(dumps(doc));
}

app.all('*', (req, res) => {
  const handler = upload.any();
  handler(req, res, (multipartErr) => {
    if (multipartErr) {
      // multer/busboy refused the body. Report it rather than 500.
      return respond(req, res, [], multipartErr);
    }

    const collect = () => {
      const fields = [];
      // req.body from multer is a plain object; insertion order is preserved
      // for string keys, which is the parser's emission order.
      if (req.body && typeof req.body === 'object') {
        for (const [name, value] of Object.entries(req.body)) {
          if (Array.isArray(value)) {
            value.forEach((v) => fields.push(field(name, v, 'text')));
          } else {
            fields.push(field(name, value, 'text'));
          }
        }
      }
      for (const file of req.files || []) {
        fields.push(field(file.fieldname, file.buffer, 'file', file.originalname));
      }
      return fields;
    };

    const ctype = (req.headers['content-type'] || '').toLowerCase();
    if (ctype.includes('multipart/')) {
      return respond(req, res, collect(), null);
    }

    const fallback = ctype.includes('json')
      ? bodyParser.json({ strict: false, limit: '10mb' })
      : bodyParser.urlencoded({ extended: true, limit: '10mb' });

    fallback(req, res, (err) => respond(req, res, err ? [] : collect(), err));
  });
});

app.listen(PORT, '0.0.0.0');
