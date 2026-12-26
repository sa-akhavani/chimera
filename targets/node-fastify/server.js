'use strict';
// Fastify target: @fastify/multipart (busboy) and @fastify/formbody.

const Fastify = require('fastify');
const { field, report, dumps, version } = require('/lib/report.js');

const PORT = Number(process.env.PORT || 8080);
const TARGET = 'node-fastify';

async function main() {
  const app = Fastify({
    logger: false,
    // Do not let Fastify reject before a parser runs: the fuzzer mutates the
    // request line and headers, and we want the body parser's verdict.
    ignoreTrailingSlash: true,
    bodyLimit: 10 * 1024 * 1024,
  });

  await app.register(require('@fastify/multipart'), {
    limits: { fileSize: 10 * 1024 * 1024, fields: 1000, files: 100 },
  });
  await app.register(require('@fastify/formbody'), { bodyLimit: 10 * 1024 * 1024 });

  // Accept any content type: an unregistered one would 415 before parsing.
  app.addContentTypeParser('*', { parseAs: 'buffer' }, (req, body, done) => {
    done(null, body);
  });

  const respond = (request, reply, fields, parseError, bodyLen) => {
    const doc = report({
      target: TARGET,
      framework: 'fastify',
      framework_version: version('fastify'),
      parser: 'busboy',
      request_id: request.headers['x-chimera-id'] || '',
      method: request.method,
      path: request.url,
      content_type: request.headers['content-type'] || null,
      body_len: bodyLen,
      fields,
      parse_error: parseError,
    });
    reply.code(200).type('application/json').send(dumps(doc));
  };

  app.all('/*', async (request, reply) => {
    const fields = [];
    let parseError = null;
    let bodyLen = 0;

    try {
      const ctype = (request.headers['content-type'] || '').toLowerCase();
      if (ctype.includes('multipart/')) {
        for await (const part of request.parts()) {
          if (part.type === 'file') {
            const buf = await part.toBuffer();
            bodyLen += buf.length;
            fields.push(field(part.fieldname, buf, 'file', part.filename));
          } else {
            fields.push(field(part.fieldname, part.value, 'text'));
          }
        }
      } else if (Buffer.isBuffer(request.body)) {
        bodyLen = request.body.length;
      } else if (request.body && typeof request.body === 'object') {
        for (const [name, value] of Object.entries(request.body)) {
          fields.push(field(name, value, 'text'));
        }
      }
    } catch (err) {
      parseError = err;
    }

    return respond(request, reply, fields, parseError, bodyLen);
  });

  // A framework-level error (bad request line, unparseable headers) still has
  // to come back as a report, or the oracle cannot tell it from a dead target.
  app.setErrorHandler((err, request, reply) => {
    respond(request, reply, [], err, 0);
  });

  await app.listen({ port: PORT, host: '0.0.0.0' });
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
