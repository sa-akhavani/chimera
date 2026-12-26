// rust-axum target: multer, the parser axum's Multipart extractor wraps.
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

const TARGET: &str = "rust-axum";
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
    target: String,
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

fn header(headers: &HeaderMap, name: &str) -> Option<String> {
    headers
        .get(name)
        .and_then(|v| v.to_str().ok())
        .map(|s| s.to_string())
}

fn build(
    headers: &HeaderMap,
    method: &Method,
    uri: &Uri,
    fields: Vec<Field>,
    parse_error: Option<String>,
    body_len: usize,
) -> Report {
    Report {
        target: TARGET.to_string(),
        lang: "rust".to_string(),
        framework: "axum".to_string(),
        framework_version: "0.8".to_string(),
        parser: "multer".to_string(),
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

    let (fields, parse_error, body_len) = if ctype.contains("multipart/") {
        parse_multipart(&raw_ctype, body.clone()).await
    } else if ctype.contains("urlencoded") {
        let (f, e) = parse_urlencoded(&body);
        (f, e, body.len())
    } else {
        (Vec::new(), None, body.len())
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
        )),
    )
}

/// Listen port.
///
/// Configurable so the fleet also runs under host networking, where every
/// target shares one network namespace and cannot all bind 8080. Under bridge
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
