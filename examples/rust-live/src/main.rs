#![allow(clippy::result_large_err)] // tungstenite's error type is large

//! A small Plotune extension in Rust.
//!
//! It implements the live-signal part of extension contract version 2 directly,
//! without the Python SDK: WebSocket server, Origin check, token proof,
//! challenge/hello/welcome, signals, subscribe, status, ping and kind 1 frames.
//!
//! It is started by Desk (method A): the token comes from
//! `PLOTUNE_EXTENSION_TOKEN`, the port is chosen by the process, one start line
//! goes to stdout, and end of file on stdin means exit.
//!
//! For the E5 benchmark it accepts `--signals N`, `--samples N` and
//! `--interval-ms N` (defaults 3, 20 and 20).

use std::collections::HashSet;
use std::io::{self, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine as _};
use hmac::{Hmac, Mac};
use rand::RngCore;
use serde_json::{json, Value};
use sha2::Sha256;
use tungstenite::handshake::server::{ErrorResponse, Request, Response};
use tungstenite::http::{HeaderValue, StatusCode};
use tungstenite::protocol::frame::coding::CloseCode;
use tungstenite::protocol::{CloseFrame, WebSocketConfig};
use tungstenite::{accept_hdr_with_config, error::Error as WsError, Message, WebSocket};

type HmacSha256 = Hmac<Sha256>;

const PATH: &str = "/plotune/v2";
const SUBPROTOCOL: &str = "plotune.extension.v2";
const TOKEN_ENV: &str = "PLOTUNE_EXTENSION_TOKEN";
const EIGHT_MIB: usize = 8 * 1024 * 1024;

#[derive(Clone)]
struct Signal {
    id: u32,
    key: String,
    name: String,
    unit: String,
}

#[derive(Clone)]
struct Config {
    signals: Vec<Signal>,
    samples: usize,
    interval: Duration,
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let signal_count = arg_usize(&args, "--signals", 3).max(1);
    let samples = arg_usize(&args, "--samples", 20).max(1);
    let interval_ms = arg_usize(&args, "--interval-ms", 20).max(1) as u64;
    let config = Arc::new(Config {
        signals: (1..=signal_count as u32)
            .map(|id| Signal {
                id,
                key: format!("rust-live/s{id:04}"),
                name: format!("s{id:04}"),
                unit: String::from("V"),
            })
            .collect(),
        samples,
        interval: Duration::from_millis(interval_ms),
    });

    let token = std::env::var(TOKEN_ENV).unwrap_or_default();
    if token.is_empty() {
        eprintln!("{TOKEN_ENV} is not set; this example is started by Desk (method A)");
        std::process::exit(1);
    }

    let listener = TcpListener::bind("127.0.0.1:0").expect("bind 127.0.0.1");
    let port = listener.local_addr().expect("local address").port();
    println!(
        "{}",
        json!({"plotune": "extension", "contract": 2, "port": port})
    );
    io::stdout().flush().ok();

    let epoch = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .expect("system time")
        .as_secs_f64();
    let stop = Arc::new(AtomicBool::new(false));
    let stdin_stop = Arc::clone(&stop);
    thread::spawn(move || {
        let mut buffer = [0u8; 1024];
        loop {
            match io::stdin().read(&mut buffer) {
                Ok(0) | Err(_) => break,
                Ok(_) => {}
            }
        }
        stdin_stop.store(true, Ordering::SeqCst);
    });

    let busy = Arc::new(AtomicBool::new(false));
    listener.set_nonblocking(true).ok();
    while !stop.load(Ordering::SeqCst) {
        match listener.accept() {
            Ok((stream, _)) => {
                stream.set_nonblocking(false).ok();
                stream.set_read_timeout(Some(Duration::from_millis(1))).ok();
                let token = token.clone();
                let stop = Arc::clone(&stop);
                let busy = Arc::clone(&busy);
                let config = Arc::clone(&config);
                thread::spawn(move || {
                    if let Err(error) = handle(stream, &token, epoch, stop, busy, config) {
                        eprintln!("connection ended: {error}");
                    }
                });
            }
            Err(error) if error.kind() == io::ErrorKind::WouldBlock => {
                thread::sleep(Duration::from_millis(20));
            }
            Err(_) => break,
        }
    }
}

fn arg_usize(args: &[String], name: &str, default: usize) -> usize {
    args.iter()
        .position(|arg| arg == name)
        .and_then(|index| args.get(index + 1))
        .and_then(|value| value.parse().ok())
        .unwrap_or(default)
}

fn handle(
    stream: TcpStream,
    token: &str,
    epoch: f64,
    stop: Arc<AtomicBool>,
    busy: Arc<AtomicBool>,
    config: Arc<Config>,
) -> Result<(), Box<dyn std::error::Error>> {
    let websocket_config = WebSocketConfig::default()
        .max_message_size(Some(EIGHT_MIB))
        .max_frame_size(Some(EIGHT_MIB));
    let mut websocket = accept_hdr_with_config(stream, on_request, Some(websocket_config))?;

    let mut nonce_bytes = [0u8; 16];
    rand::thread_rng().fill_bytes(&mut nonce_bytes);
    let extension_nonce = URL_SAFE_NO_PAD.encode(nonce_bytes);
    send_json(
        &mut websocket,
        json!({"type": "challenge", "nonce": extension_nonce}),
    )?;

    let hello = match wait_for_hello(&mut websocket) {
        Some(value) => value,
        None => {
            close(&mut websocket, 4400, "no hello");
            return Ok(());
        }
    };
    if hello.get("type").and_then(Value::as_str) != Some("hello") {
        close(&mut websocket, 4400, "first message");
        return Ok(());
    }
    let versions = hello.get("versions").and_then(Value::as_array);
    let has_v2 = versions
        .map(|items| items.iter().any(|item| item.as_i64() == Some(2)))
        .unwrap_or(false);
    if !has_v2 {
        close(&mut websocket, 4406, "version");
        return Ok(());
    }
    let app_nonce = hello.get("nonce").and_then(Value::as_str).unwrap_or("");
    if !valid_nonce(app_nonce) {
        close(&mut websocket, 4400, "nonce");
        return Ok(());
    }
    let app = hello.get("app");
    let app_name = app
        .and_then(|value| value.get("name"))
        .and_then(Value::as_str)
        .unwrap_or("");
    if app_name != "desk" && app_name != "bridge-web" {
        close(&mut websocket, 4400, "app");
        return Ok(());
    }
    let window = hello.get("window").and_then(Value::as_i64).unwrap_or(0);
    if window < EIGHT_MIB as i64 {
        close(&mut websocket, 4400, "window");
        return Ok(());
    }
    let expected_app_proof = make_proof(token, "app", &extension_nonce, app_nonce);
    let received_app_proof = hello.get("proof").and_then(Value::as_str).unwrap_or("");
    if !constant_time_eq(&expected_app_proof, received_app_proof) {
        close(&mut websocket, 4401, "proof");
        return Ok(());
    }
    if busy.swap(true, Ordering::SeqCst) {
        close(&mut websocket, 4409, "busy");
        return Ok(());
    }
    let _busy = BusyGuard(Arc::clone(&busy));

    let hello_id = hello.get("id").and_then(Value::as_i64).unwrap_or(1);
    let extension_proof = make_proof(token, "extension", &extension_nonce, app_nonce);
    send_json(
        &mut websocket,
        json!({
            "type": "welcome",
            "re": hello_id,
            "version": 2,
            "proof": extension_proof,
            "extension": {"id": "plotune-rust-live", "name": "Rust Live", "version": "1.0.0"},
            "features": ["signals"],
            "epoch": epoch,
        }),
    )?;
    send_signals(&mut websocket, &config.signals)?;
    send_json(
        &mut websocket,
        json!({"type": "status", "state": "running"}),
    )?;

    let mut subscribed: HashSet<u32> = HashSet::new();
    let mut seq: u32 = 0;
    let mut sample_time = 0.0f64;
    let mut last_frame = Instant::now() - config.interval;
    let mut last_ping = Instant::now();
    let mut last_pong = Instant::now();
    let mut frame = Vec::with_capacity(16 + config.signals.len() * (16 + config.samples * 16));

    while !stop.load(Ordering::SeqCst) {
        match read_message(&mut websocket) {
            Ok(None) => {}
            Ok(Some(Message::Text(text))) => {
                match handle_text(&mut websocket, &text, &mut subscribed, &config.signals)? {
                    Outcome::Continue => {}
                    Outcome::Stop => break,
                }
            }
            Ok(Some(Message::Binary(_))) => {
                close(&mut websocket, 4400, "binary");
                break;
            }
            Ok(Some(Message::Ping(_))) | Ok(Some(Message::Pong(_))) => {
                last_pong = Instant::now();
            }
            Ok(Some(Message::Close(_))) => break,
            Ok(Some(_)) => {}
            Err(WsError::Capacity(_)) => {
                // Let the rest of the oversized message reach the socket so
                // the close frame can be delivered instead of a TCP reset.
                thread::sleep(Duration::from_millis(250));
                close(&mut websocket, 1009, "too large");
                break;
            }
            Err(_) => break,
        }

        if last_frame.elapsed() >= config.interval {
            if !subscribed.is_empty() {
                seq = seq.wrapping_add(1);
                build_frame(&mut frame, seq, &config, &subscribed, &mut sample_time);
                websocket.send(Message::binary(frame.clone()))?;
                websocket.flush()?;
            }
            last_frame = Instant::now();
        }

        if last_ping.elapsed() >= Duration::from_secs(10) {
            if last_pong.elapsed() > Duration::from_secs(30) {
                close(&mut websocket, 4400, "pong");
                break;
            }
            websocket.send(Message::Ping(Vec::new().into()))?;
            websocket.flush()?;
            last_ping = Instant::now();
        }
    }
    Ok(())
}

enum Outcome {
    Continue,
    Stop,
}

fn handle_text(
    websocket: &mut WebSocket<TcpStream>,
    text: &str,
    subscribed: &mut HashSet<u32>,
    signals: &[Signal],
) -> Result<Outcome, WsError> {
    let message: Value = match serde_json::from_str(text) {
        Ok(value) => value,
        Err(_) => {
            close(websocket, 4400, "json");
            return Ok(Outcome::Stop);
        }
    };
    let kind = message.get("type").and_then(Value::as_str).unwrap_or("");
    let request_id = message.get("id").and_then(Value::as_i64);

    if request_id.is_none() {
        match kind {
            "bye" => {
                close(websocket, 1000, "bye");
                return Ok(Outcome::Stop);
            }
            _ => return Ok(Outcome::Continue),
        }
    }
    let request_id = request_id.unwrap_or(0);
    match kind {
        "ping" => send_json(websocket, json!({"type": "ok", "re": request_id}))?,
        "subscribe" => {
            let ids = message.get("signals").and_then(Value::as_array);
            let mut next = HashSet::new();
            if let Some(items) = ids {
                for item in items {
                    if let Some(id) = item.as_u64() {
                        if signals.iter().any(|signal| signal.id as u64 == id) {
                            next.insert(id as u32);
                        }
                    }
                }
            }
            *subscribed = next;
            send_json(websocket, json!({"type": "ok", "re": request_id}))?;
        }
        "settings.get" | "settings.apply" | "settings.action" | "file.open" | "file.samples"
        | "sink.open" | "sink.close" => {
            send_json(
                websocket,
                json!({"type": "error", "re": request_id, "code": "not_supported", "message": "This feature is not offered"}),
            )?;
        }
        _ => send_json(
            websocket,
            json!({"type": "error", "re": request_id, "code": "unknown_type", "message": "This request is not known"}),
        )?,
    }
    Ok(Outcome::Continue)
}

fn build_frame(
    frame: &mut Vec<u8>,
    seq: u32,
    config: &Config,
    subscribed: &HashSet<u32>,
    sample_time: &mut f64,
) {
    let count = config.samples;
    let start = *sample_time;
    *sample_time = start + count as f64 * 0.001;
    frame.clear();
    frame.reserve(16 + config.signals.len() * (16 + count * 16));
    frame.push(1);
    frame.extend_from_slice(&[0, 0, 0]);
    frame.extend_from_slice(&seq.to_le_bytes());
    frame.extend_from_slice(&0u32.to_le_bytes());
    frame.extend_from_slice(&0u32.to_le_bytes());

    let mut first = true;
    for signal in &config.signals {
        if !subscribed.contains(&signal.id) {
            continue;
        }
        frame.extend_from_slice(&signal.id.to_le_bytes());
        frame.extend_from_slice(&(count as u32).to_le_bytes());
        frame.extend_from_slice(&(if first { 0u32 } else { 1u32 }).to_le_bytes());
        frame.extend_from_slice(&0u32.to_le_bytes());
        if first {
            for index in 0..count {
                let time = start + index as f64 * 0.001;
                frame.extend_from_slice(&time.to_le_bytes());
            }
            first = false;
        }
        let offset = signal.id as f64 * 0.001;
        for index in 0..count {
            let time = start + index as f64 * 0.001;
            let value = (2.0 * std::f64::consts::PI * time + offset).sin();
            frame.extend_from_slice(&value.to_le_bytes());
        }
    }
}

fn wait_for_hello(websocket: &mut WebSocket<TcpStream>) -> Option<Value> {
    let deadline = Instant::now() + Duration::from_secs(5);
    while Instant::now() < deadline {
        match read_message(websocket) {
            Ok(Some(Message::Text(text))) => match serde_json::from_str::<Value>(&text) {
                Ok(value) => return Some(value),
                Err(_) => return None,
            },
            Ok(Some(Message::Binary(_))) => return None,
            Ok(Some(_)) => {}
            Ok(None) => {}
            Err(_) => return None,
        }
    }
    None
}

fn read_message(websocket: &mut WebSocket<TcpStream>) -> Result<Option<Message>, WsError> {
    match websocket.read() {
        Ok(message) => Ok(Some(message)),
        Err(WsError::Io(error))
            if error.kind() == io::ErrorKind::WouldBlock
                || error.kind() == io::ErrorKind::TimedOut =>
        {
            Ok(None)
        }
        Err(error) => Err(error),
    }
}

fn send_signals(websocket: &mut WebSocket<TcpStream>, signals: &[Signal]) -> Result<(), WsError> {
    let entries: Vec<Value> = signals
        .iter()
        .map(|signal| {
            json!({
                "id": signal.id,
                "key": signal.key,
                "name": signal.name,
                "group": ["rust"],
                "unit": signal.unit,
                "kind": "number",
            })
        })
        .collect();
    send_json(
        websocket,
        json!({"type": "signals", "add": entries, "remove": []}),
    )
}

fn send_json(websocket: &mut WebSocket<TcpStream>, value: Value) -> Result<(), WsError> {
    websocket.send(Message::text(value.to_string()))?;
    websocket.flush()
}

fn close(websocket: &mut WebSocket<TcpStream>, code: u16, reason: &str) {
    let _ = websocket.close(Some(CloseFrame {
        code: CloseCode::from(code),
        reason: reason.into(),
    }));
    let _ = websocket.flush();
}

fn make_proof(token: &str, role: &str, extension_nonce: &str, app_nonce: &str) -> String {
    let mut mac = HmacSha256::new_from_slice(token.as_bytes()).expect("hmac key");
    mac.update(format!("plotune-extension-v2:{role}:{extension_nonce}:{app_nonce}").as_bytes());
    URL_SAFE_NO_PAD.encode(mac.finalize().into_bytes())
}

fn valid_nonce(value: &str) -> bool {
    URL_SAFE_NO_PAD
        .decode(value)
        .map(|bytes| bytes.len() == 16)
        .unwrap_or(false)
}

fn constant_time_eq(left: &str, right: &str) -> bool {
    let left = left.as_bytes();
    let right = right.as_bytes();
    if left.len() != right.len() {
        return false;
    }
    let mut difference = 0u8;
    for index in 0..left.len() {
        difference |= left[index] ^ right[index];
    }
    difference == 0
}

struct BusyGuard(Arc<AtomicBool>);

impl Drop for BusyGuard {
    fn drop(&mut self) {
        self.0.store(false, Ordering::SeqCst);
    }
}

fn on_request(request: &Request, response: Response) -> Result<Response, ErrorResponse> {
    if request.uri().path() != PATH {
        return Err(error_response(StatusCode::NOT_FOUND, "not found"));
    }
    if let Some(origin) = request.headers().get("Origin") {
        let origin = origin.to_str().unwrap_or("");
        let allowed = matches!(
            origin,
            "https://bridge.plotune.net" | "tauri://localhost" | "http://tauri.localhost"
        );
        if !allowed {
            return Err(error_response(StatusCode::FORBIDDEN, "forbidden"));
        }
    }
    let offered = request
        .headers()
        .get("Sec-WebSocket-Protocol")
        .and_then(|value| value.to_str().ok())
        .unwrap_or("");
    if !offered.split(',').any(|part| part.trim() == SUBPROTOCOL) {
        return Err(error_response(StatusCode::BAD_REQUEST, "subprotocol"));
    }
    let mut response = response;
    response.headers_mut().insert(
        "Sec-WebSocket-Protocol",
        HeaderValue::from_static(SUBPROTOCOL),
    );
    Ok(response)
}

fn error_response(status: StatusCode, text: &str) -> ErrorResponse {
    let mut response = tungstenite::http::Response::new(Some(text.to_string()));
    *response.status_mut() = status;
    response
}
