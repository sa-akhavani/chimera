'use strict';
// hapi target: subtext/pez, hapi's own multipart stack. Distinct from busboy
// and formidable, which is why hapi earns a slot on a 20-target fleet.

const Hapi = require('@hapi/hapi');
const { field, report, dumps, version } = require('/lib/report.js');

const PORT = Number(process.env.PORT || 8080);
const TARGET = 'node-hapi';

function buildReport(request, fields, parseError, bodyLen) {
  return report({
    target: TARGET,
    framework: 'hapi',
    framework_version: version('@hapi/hapi'),
    parser: 'pez',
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

  server.route({
    method: '*',
    path: '/{p*}',
    options: { payload: { parse: true, output: 'data', failAction: 'ignore' } },
    handler: (request, h) => {
      const fields = [];
      let parseError = null;
      let bodyLen = 0;

      const payload = request.payload;
      if (payload instanceof Error) {
        parseError = payload;
      } else if (Buffer.isBuffer(payload)) {
        bodyLen = payload.length;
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
        .response(dumps(buildReport(request, fields, parseError, bodyLen)))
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
