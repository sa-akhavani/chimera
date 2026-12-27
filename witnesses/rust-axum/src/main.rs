// rust-axum witness: multer, the parser axum's Multipart extractor wraps.
//
// multer is driven directly rather than through the extractor. Same parser,
// same version, same behaviour -- but the extractor rejects a non-multipart
// request before the handler runs, which would make every urlencoded and JSON
// body score reject_server and erase most of the matrix.

use axum::{
    body::Bytes,
    http::{HeaderMap, Method, StatusCode, Uri},
    response::IntoResponse,
    routing::any,
    Json, Router,
};
use futures_util::stream;
use serde::Serialize;

const WITNESS: &str = "rust-axum";
const MAX_VALUE: usize = 4096;

#[derive(Serialize)]
struct Field {
    name: String,
    value: String,
    kind: String,
    filename: Option<String>,
    value_truncated: bool,
}

#[derive(Serialize)]
struct Report {
    witness: String,
    lang: String,
    framework: String,
    framework_version: String,
    parser: String,
    request_id: String,
    method: String,
    path: String,
    content_type: Option<String>,
    body_len: usize,
    fields: Vec<Field>,
    parse_error: Option<String>,
}

fn mk_field(name: String, value: Vec<u8>, kind: &str, filename: Option<String>) -> Field {
    // One byte -> one char, so invalid UTF-8 a parser emitted survives intact.
    let text: String = value.iter().map(|&b| b as char).collect();
    let truncated = text.chars().count() > MAX_VALUE;
    Field {
        name,
        value: text.chars().take(MAX_VALUE).collect(),
        kind: kind.to_string(),
        filename,
        value_truncated: truncated,
    }
}

/// Top-level JSON object members, in document order.
///
/// `serde_json`'s default `Map` is a `BTreeMap`, which sorts keys -- that would
/// silently reorder every field and the oracle's criterion is about the FIRST
/// one. The `preserve_order` feature swaps it for an `IndexMap`, which keeps
/// document order.
fn fields_from_json(raw: &[u8]) -> (Vec<Field>, Option<String>) {
    let mut out: Vec<Field> = Vec::new();
    let text = match std::str::from_utf8(raw) {
        Ok(t) => t,
        Err(e) => return (out, Some(format!("{e}"))),
    };
    let doc: serde_json::Value = match serde_json::from_str(text) {
        Ok(v) => v,
        Err(e) => return (out, Some(format!("{e}"))),
    };
    let obj = match &doc {
        serde_json::Value::Object(_) => &doc,
        serde_json::Value::Array(items) => match items.first() {
            Some(first) => first,
            None => return (out, None),
        },
        _ => return (out, None),
    };
    if let serde_json::Value::Object(map) = obj {
        for (name, value) in map {
            let rendered = match value {
                serde_json::Value::String(s) => s.clone(),
                other => other.to_string(),
            };
            out.push(mk_field(name.clone(), rendered.into_bytes(), "text", None));
        }
    }
    (out, None)
}

/// Children of the document element, in order: tag is the name, character data
/// the value; attributes are reported as `tag@attr`.
///
/// quick-xml is the de-facto Rust XML parser. No entity expansion limit or DTD
/// handling is configured deliberately -- what the default does is the measurement.
fn fields_from_xml(raw: &[u8]) -> (Vec<Field>, Option<String>) {
    use quick_xml::events::Event;
    use quick_xml::Reader;

    let mut out: Vec<Field> = Vec::new();
    let mut reader = Reader::from_reader(raw);
    let mut buf = Vec::new();
    let mut depth = 0usize;
    let mut current: Option<String> = None;
    let mut text = Vec::new();
    let mut pending: Vec<Field> = Vec::new();

    loop {
        match reader.read_event_into(&mut buf) {
            Ok(Event::Start(e)) => {
                depth += 1;
                if depth == 2 {
                    let name = String::from_utf8_lossy(e.name().as_ref()).to_string();
                    pending.clear();
                    for attr in e.attributes().flatten() {
                        let key = String::from_utf8_lossy(attr.key.as_ref()).to_string();
                        let value = attr.value.to_vec();
                        pending.push(mk_field(format!("{name}@{key}"), value, "text", None));
                    }
                    current = Some(name);
                    text.clear();
                }
            }
            Ok(Event::Text(e)) => {
                if depth == 2 {
                    text.extend_from_slice(e.as_ref());
                }
            }
            // quick-xml reports CDATA as its own event, not as Text. Omitting
            // this arm made both Rust witnesses return an empty value for any
            // CDATA content while all eighteen other parsers returned it --
            // which the oracle correctly flagged as a content disagreement, and
            // which was a harness bug, not a parser difference. Handling the
            // parser's API properly is part of the contract.
            Ok(Event::CData(e)) => {
                if depth == 2 {
                    text.extend_from_slice(e.as_ref());
                }
            }
            Ok(Event::End(_)) => {
                if depth == 2 {
                    if let Some(name) = current.take() {
                        out.push(mk_field(name, text.clone(), "text", None));
                        out.append(&mut pending);
                    }
                }
                depth = depth.saturating_sub(1);
            }
            Ok(Event::Eof) => break,
            Err(e) => return (out, Some(format!("{e}"))),
            _ => {}
        }
        buf.clear();
    }
    (out, None)
}

/// Coarse Content-Type dispatch, substring-wise and case-insensitive.
fn body_kind(content_type: &str) -> &'static str {
    let ct = content_type.to_lowercase();
    if ct.contains("multipart/") {
        "multipart"
    } else if ct.contains("urlencoded") {
        "urlencoded"
    } else if ct.contains("json") {
        "json"
    } else if ct.contains("xml") {
        "xml"
    } else {
        "other"
    }
}

fn header(headers: &HeaderMap, name: &str) -> Option<String> {
    headers
        .get(name)
        .and_then(|v| v.to_str().ok())
        .map(|s| s.to_string())
}

#[allow(clippy::too_many_arguments)]
fn build(
    headers: &HeaderMap,
    method: &Method,
    uri: &Uri,
    fields: Vec<Field>,
    parse_error: Option<String>,
    body_len: usize,
    parser: &str,
) -> Report {
    Report {
        witness: WITNESS.to_string(),
        lang: "rust".to_string(),
        framework: "axum".to_string(),
        framework_version: "0.8".to_string(),
        parser: parser.to_string(),
        request_id: header(headers, "x-chimera-id").unwrap_or_default(),
        method: method.to_string(),
        path: uri.path().to_string(),
        content_type: header(headers, "content-type"),
        body_len,
        fields,
        parse_error,
    }
}

async fn parse_multipart(
    content_type: &str,
    body: Bytes,
) -> (Vec<Field>, Option<String>, usize) {
    let mut fields: Vec<Field> = Vec::new();
    let mut body_len: usize = 0;

    // multer derives the boundary from the Content-Type itself, so a malformed
    // or absent boundary parameter is multer's verdict to give, not ours.
    let boundary = match multer::parse_boundary(content_type) {
        Ok(b) => b,
        Err(e) => return (fields, Some(format!("{e}")), body.len()),
    };

    let chunk: Result<Bytes, std::io::Error> = Ok(body.clone());
    let body_stream = stream::once(async move { chunk });
    let mut multipart = multer::Multipart::new(body_stream, boundary);

    loop {
        match multipart.next_field().await {
            Ok(Some(field)) => {
                let name = field.name().unwrap_or("").to_string();
                let filename = field.file_name().map(|s| s.to_string());
                match field.bytes().await {
                    Ok(bytes) => {
                        body_len += bytes.len();
                        let kind = if filename.is_some() { "file" } else { "text" };
                        fields.push(mk_field(name, bytes.to_vec(), kind, filename));
                    }
                    Err(e) => return (fields, Some(format!("{e}")), body_len),
                }
            }
            Ok(None) => break,
            Err(e) => return (fields, Some(format!("{e}")), body_len),
        }
    }

    (fields, None, body_len)
}

fn parse_urlencoded(body: &Bytes) -> (Vec<Field>, Option<String>) {
    let mut fields: Vec<Field> = Vec::new();
    let mut parse_error: Option<String> = None;
    let text: String = body.iter().map(|&b| b as char).collect();

    for pair in text.split('&') {
        if pair.is_empty() {
            continue;
        }
        let (raw_name, raw_value) = pair.split_once('=').unwrap_or((pair, ""));
        match (
            urlencoding::decode(raw_name),
            urlencoding::decode(raw_value),
        ) {
            (Ok(n), Ok(v)) => {
                fields.push(mk_field(n.to_string(), v.as_bytes().to_vec(), "text", None))
            }
            _ => {
                if parse_error.is_none() {
                    parse_error = Some("percent-decode failed".to_string());
                }
            }
        }
    }
    (fields, parse_error)
}

async fn echo(
    headers: HeaderMap,
    method: Method,
    uri: Uri,
    body: Bytes,
) -> impl IntoResponse {
    let raw_ctype = header(&headers, "content-type").unwrap_or_default();
    let ctype = raw_ctype.to_lowercase();

    let kind = body_kind(&ctype);
    let mut parser = "multer";

    let (fields, parse_error, body_len) = match kind {
        "multipart" => parse_multipart(&raw_ctype, body.clone()).await,
        "json" => {
            parser = "rust-serde_json";
            let (f, e) = fields_from_json(&body);
            (f, e, body.len())
        }
        "xml" => {
            parser = "rust-quick-xml";
            let (f, e) = fields_from_xml(&body);
            (f, e, body.len())
        }
        _ => {
            parser = "rust-urlencoding";
            let (f, e) = parse_urlencoded(&body);
            (f, e, body.len())
        }
    };

    (
        StatusCode::OK,
        Json(build(
            &headers,
            &method,
            &uri,
            fields,
            parse_error,
            body_len,
            parser,
        )),
    )
}

/// Listen port.
///
/// Configurable so the fleet also runs under host networking, where every
/// witness shares one network namespace and cannot all bind 8080. Under bridge
/// networking the default is used and the port mapping does the work.
fn listen_port() -> u16 {
    std::env::var("PORT")
        .ok()
        .and_then(|p| p.parse().ok())
        .unwrap_or(8080)
}

#[tokio::main]
async fn main() {
    let app = Router::new().fallback(any(echo));
    let addr = format!("0.0.0.0:{}", listen_port());
    let listener = tokio::net::TcpListener::bind(&addr)
        .await
        .unwrap_or_else(|e| panic!("bind {addr}: {e}"));
    axum::serve(listener, app).await.expect("serve");
}
