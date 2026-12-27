'use strict';
// hapi witness: subtext/pez, hapi's own multipart stack. Distinct from busboy
// and formidable, which is why hapi earns a slot on a 20-witness fleet.

const Hapi = require('@hapi/hapi');
const { field, report, dumps, version, fieldsFromJson, fieldsFromXml,
        bodyKind, JSON_PARSER, XML_PARSER } = require('/lib/report.js');
const { XMLParser } = require('fast-xml-parser');

const PORT = Number(process.env.PORT || 8080);
const WITNESS = 'node-hapi';

function buildReport(request, fields, parseError, bodyLen, parser) {
  return report({
    witness: WITNESS,
    framework: 'hapi',
    framework_version: version('@hapi/hapi'),
    parser: parser || 'pez',
    request_id: request.headers['x-chimera-id'] || '',
    method: (request.method || '').toUpperCase(),
    path: request.path || '',
    content_type: request.headers['content-type'] || null,
    body_len: bodyLen,
    fields,
    parse_error: parseError,
  });
}

async function main() {
  const server = Hapi.server({
    port: PORT,
    host: '0.0.0.0',
    routes: {
      payload: {
        // 'parse: true' with output 'data' runs subtext/pez, which is the point.
        parse: true,
        output: 'data',
        multipart: { output: 'data' },
        allow: undefined,
        maxBytes: 10 * 1024 * 1024,
        // Never fail the request on a bad payload -- hand it to the handler so
        // the error becomes a report instead of a 400.
        failAction: 'ignore',
      },
    },
  });

  // subtext (hapi's payload layer) does not parse application/xml: with
  // failAction 'ignore' it yields a null payload, so the handler never sees the
  // bytes at all. Capture them here, before payload processing, for XML only --
  // leaving multipart, urlencoded and JSON to go through subtext as they
  // should, since that is the behaviour under test.
  server.ext('onRequest', (request, h) => {
    if (bodyKind(request.headers['content-type']) !== 'xml') return h.continue;
    return new Promise((resolve) => {
      const chunks = [];
      request.raw.req.on('data', (c) => chunks.push(c));
      request.raw.req.on('end', () => {
        request.app.rawXml = Buffer.concat(chunks);
        resolve(h.continue);
      });
      request.raw.req.on('error', () => {
        request.app.rawXml = Buffer.alloc(0);
        resolve(h.continue);
      });
    });
  });

  server.route({
    method: '*',
    path: '/{p*}',
    options: { payload: { parse: true, output: 'data', failAction: 'ignore' } },
    handler: (request, h) => {
      const fields = [];
      let parseError = null;
      let bodyLen = 0;
      const kind = bodyKind(request.headers['content-type']);
      let parser = 'pez';

      const payload = kind === 'xml'
        ? (request.app.rawXml || Buffer.alloc(0))
        : request.payload;

      if (payload instanceof Error) {
        parseError = payload;
      } else if (Buffer.isBuffer(payload) && (kind === 'xml' || kind === 'json')) {
        // hapi hands back a raw Buffer for a type subtext does not parse.
        bodyLen = payload.length;
        if (kind === 'xml') {
          parser = XML_PARSER;
          const [xmlFields, xmlErr] = fieldsFromXml(payload, XMLParser);
          fields.push(...xmlFields);
          if (xmlErr) parseError = xmlErr;
        } else {
          parser = JSON_PARSER;
          const [jsonFields, jsonErr] = fieldsFromJson(payload);
          fields.push(...jsonFields);
          if (jsonErr) parseError = jsonErr;
        }
      } else if (Buffer.isBuffer(payload)) {
        bodyLen = payload.length;
      } else if (payload && typeof payload === 'object' && kind === 'json') {
        // subtext parsed the JSON itself.
        parser = 'subtext-json/' + JSON_PARSER;
        for (const [name, value] of Object.entries(payload)) {
          fields.push(field(name, typeof value === 'object' && value !== null
            ? JSON.stringify(value) : value, 'text'));
        }
      } else if (payload && typeof payload === 'object') {
        for (const [name, value] of Object.entries(payload)) {
          if (Buffer.isBuffer(value)) {
            bodyLen += value.length;
            fields.push(field(name, value, 'file', null));
          } else if (value && typeof value === 'object' && value.filename !== undefined) {
            fields.push(field(name, value.payload, 'file', value.filename));
          } else {
            fields.push(field(name, value, 'text'));
          }
        }
      }

      return h
        .response(dumps(buildReport(request, fields, parseError, bodyLen, parser)))
        .code(200)
        .type('application/json');
    },
  });

  // Turn hapi's own 4xx/5xx into a report so it is distinguishable from silence.
  server.ext('onPreResponse', (request, h) => {
    const res = request.response;
    if (!res.isBoom) return h.continue;
    return h
      .response(dumps(buildReport(request, [], res, 0)))
      .code(200)
      .type('application/json');
  });

  await server.start();
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
