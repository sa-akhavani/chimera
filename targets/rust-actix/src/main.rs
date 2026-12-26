// rust-actix target: actix-multipart.
//
// actix-web ships its own multipart implementation on top of its own HTTP
// codec, so this target is independent of axum/multer below.

use actix_web::{web, App, HttpRequest, HttpResponse, HttpServer};
use actix_multipart::Multipart;
use futures_util::StreamExt;
use serde::Serialize;

const TARGET: &str = "rust-actix";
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
    // latin-1 style decode: every byte maps to one char, so a parser that
    // emitted invalid UTF-8 is reported as having emitted it.
    let text: String = value.iter().map(|&b| b as char).collect();
    let truncated = text.len() > MAX_VALUE;
    Field {
        name,
        value: text.chars().take(MAX_VALUE).collect(),
        kind: kind.to_string(),
        filename,
        value_truncated: truncated,
    }
}

fn header(req: &HttpRequest, name: &str) -> Option<String> {
    req.headers()
        .get(name)
        .and_then(|v| v.to_str().ok())
        .map(|s| s.to_string())
}

fn build(req: &HttpRequest, fields: Vec<Field>, parse_error: Option<String>, body_len: usize) -> Report {
    Report {
        target: TARGET.to_string(),
        lang: "rust".to_string(),
        framework: "actix-web".to_string(),
        framework_version: "4".to_string(),
        parser: "actix-multipart".to_string(),
        request_id: header(req, "X-Chimera-Id").unwrap_or_default(),
        method: req.method().to_string(),
        path: req.path().to_string(),
        content_type: header(req, "Content-Type"),
        body_len,
        fields,
        parse_error,
    }
}

async fn echo(req: HttpRequest, payload: web::Payload) -> HttpResponse {
    let ctype = header(&req, "Content-Type").unwrap_or_default().to_lowercase();
    let mut fields: Vec<Field> = Vec::new();
    let mut parse_error: Option<String> = None;
    let mut body_len: usize = 0;

    if ctype.contains("multipart/") {
        let mut mp = Multipart::new(req.headers(), payload);
        while let Some(item) = mp.next().await {
            match item {
                Ok(mut part) => {
                    let cd = part.content_disposition().cloned();
                    let name = cd
                        .as_ref()
                        .and_then(|d| d.get_name())
                        .unwrap_or("")
                        .to_string();
                    let filename = cd
                        .as_ref()
                        .and_then(|d| d.get_filename())
                        .map(|s| s.to_string());
                    let mut buf: Vec<u8> = Vec::new();
                    while let Some(chunk) = part.next().await {
                        match chunk {
                            Ok(bytes) => buf.extend_from_slice(&bytes),
                            Err(e) => {
                                parse_error = Some(format!("{e}"));
                                break;
                            }
                        }
                    }
                    body_len += buf.len();
                    let kind = if filename.is_some() { "file" } else { "text" };
                    fields.push(mk_field(name, buf, kind, filename));
                }
                Err(e) => {
                    parse_error = Some(format!("{e}"));
                    break;
                }
            }
        }
    } else {
        let mut raw: Vec<u8> = Vec::new();
        let mut stream = payload;
        while let Some(chunk) = stream.next().await {
            match chunk {
                Ok(bytes) => raw.extend_from_slice(&bytes),
                Err(e) => {
                    parse_error = Some(format!("{e}"));
                    break;
                }
            }
        }
        body_len = raw.len();
        if ctype.contains("urlencoded") {
            let text: String = raw.iter().map(|&b| b as char).collect();
            for pair in text.split('&') {
                if pair.is_empty() {
                    continue;
                }
                let (raw_name, raw_value) = match pair.split_once('=') {
                    Some((n, v)) => (n, v),
                    None => (pair, ""),
                };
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
        }
    }

    HttpResponse::Ok()
        .content_type("application/json")
        .json(build(&req, fields, parse_error, body_len))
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

#[actix_web::main]
async fn main() -> std::io::Result<()> {
    HttpServer::new(|| App::new().default_service(web::to(echo)))
        .bind(("0.0.0.0", listen_port()))?
        .run()
        .await
}
