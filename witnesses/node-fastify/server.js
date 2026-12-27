'use strict';
// Fastify witness: @fastify/multipart (busboy) and @fastify/formbody.

const Fastify = require('fastify');
const { field, report, dumps, version, fieldsFromJson, fieldsFromXml,
        bodyKind, JSON_PARSER, XML_PARSER } = require('/lib/report.js');
const { XMLParser } = require('fast-xml-parser');

const PORT = Number(process.env.PORT || 8080);
const WITNESS = 'node-fastify';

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

  const respond = (request, reply, fields, parseError, bodyLen, parser) => {
    const doc = report({
      witness: WITNESS,
      framework: 'fastify',
      framework_version: version('fastify'),
      parser: parser || 'busboy',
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
    const kind = bodyKind(request.headers['content-type']);
    let parser = 'busboy';

    try {
      if (kind === 'multipart') {
        for await (const part of request.parts()) {
          if (part.type === 'file') {
            const buf = await part.toBuffer();
            bodyLen += buf.length;
            fields.push(field(part.fieldname, buf, 'file', part.filename));
          } else {
            fields.push(field(part.fieldname, part.value, 'text'));
          }
        }
      } else {
        const raw = Buffer.isBuffer(request.body)
          ? request.body
          : Buffer.from(typeof request.body === 'string' ? request.body : '', 'utf8');
        bodyLen = raw.length;

        if (kind === 'json') {
          // Fastify's built-in application/json parser takes precedence over
          // the catch-all registered above, so request.body arrives already
          // parsed. That IS the behaviour to measure -- re-parsing a Buffer
          // that was never populated reported "unexpected end of JSON input"
          // for every request.
          parser = 'fastify-json/' + JSON_PARSER;
          if (request.body && typeof request.body === 'object'
              && !Buffer.isBuffer(request.body)) {
            for (const [name, value] of Object.entries(request.body)) {
              fields.push(field(name, typeof value === 'object' && value !== null
                ? JSON.stringify(value) : value, 'text'));
            }
          } else {
            const [jsonFields, jsonErr] = fieldsFromJson(raw);
            fields.push(...jsonFields);
            if (jsonErr) parseError = jsonErr;
          }
        } else if (kind === 'xml') {
          parser = XML_PARSER;
          const [xmlFields, xmlErr] = fieldsFromXml(raw, XMLParser);
          fields.push(...xmlFields);
          if (xmlErr) parseError = xmlErr;
        } else if (request.body && typeof request.body === 'object'
                   && !Buffer.isBuffer(request.body)) {
          // @fastify/formbody has already parsed an urlencoded body.
          parser = '@fastify/formbody';
          for (const [name, value] of Object.entries(request.body)) {
            fields.push(field(name, value, 'text'));
          }
        }
      }
    } catch (err) {
      parseError = err;
    }

    return respond(request, reply, fields, parseError, bodyLen, parser);
  });

  // A framework-level error (bad request line, unparseable headers) still has
  // to come back as a report, or the oracle cannot tell it from a dead witness.
  app.setErrorHandler((err, request, reply) => {
    respond(request, reply, [], err, 0, 'busboy');
  });

  await app.listen({ port: PORT, host: '0.0.0.0' });
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
