//! Client of the organization's MAD server (`server/`). When `mad.server.enabled`, the MAD
//! commands are proxied here and the server's event stream is relayed to `madi:mad`.
//!
//! The employee token is read from the OS credential store and only travels in the
//! `Authorization` header: never to the frontend, logs, events or error messages. Plain
//! `http://` is accepted only for this machine; redirects are never followed.

use std::hash::{DefaultHasher, Hash, Hasher};
use std::net::IpAddr;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use futures_util::StreamExt;
use reqwest::{Method, Url};
use serde::Serialize;
use serde_json::{Value, json};
use tokio_util::sync::CancellationToken;

use super::ServerSettings;
use crate::error::{AppError, AppResult};
use crate::llm::http::{error_message, network_message};
use crate::llm::sse::SseParser;
use crate::secrets::{SecretKey, Secrets};

/// Emits raw JSON on `madi:mad`. The frontend validates every event with `parseMadEvent`.
pub type RawEmitter = Arc<dyn Fn(Value) + Send + Sync>;
pub type ServerSource = Arc<dyn Fn() -> ServerSettings + Send + Sync>;

const MAX_BODY: usize = 32 * 1024 * 1024;
const MAX_EVENT: usize = 2 * 1024 * 1024;
/// The server sends a keepalive every 15 s; a silent stream for this long is dead.
const IDLE: Duration = Duration::from_secs(45);
const MAX_BACKOFF_SECS: u64 = 30;
const UNAUTHORIZED_RETRY_SECS: u64 = 60;

/// Event types relayed from the server; anything else is dropped.
const RELAYED: [&str; 16] = [
    "goal",
    "plan",
    "task",
    "log",
    "cost",
    "evidence",
    "artifact",
    "answerDelta",
    "done",
    "approval",
    "approvalClosed",
    "question",
    "questionClosed",
    "kb",
    "kbProgress",
    "goalDeleted",
];

/// Validates the server address: `https://`, or `http://` only for loopback; no
/// credentials, query or fragment.
pub fn base_url(raw: &str) -> Result<Url, &'static str> {
    let url = Url::parse(raw.trim()).map_err(|_| "the MAD server URL is not valid")?;
    if !url.username().is_empty() || url.password().is_some() || url.query().is_some() || url.fragment().is_some() {
        return Err("the MAD server URL must not carry credentials, a query or a fragment");
    }
    let host = url.host_str().unwrap_or_default();
    match url.scheme() {
        "https" if !host.is_empty() => Ok(url),
        "http" if is_loopback(host) => Ok(url),
        _ => Err("the MAD server URL must use https:// (plain http only on this machine)"),
    }
}

fn is_loopback(host: &str) -> bool {
    let h = host.trim_start_matches('[').trim_end_matches(']');
    h.eq_ignore_ascii_case("localhost") || h.parse::<IpAddr>().is_ok_and(|ip| ip.is_loopback())
}

/// Ids that go into URL paths. The server issues them; anything else is refused before a
/// request is made.
pub fn safe_segment(id: &str) -> AppResult<&str> {
    let ok = (1..=100).contains(&id.len()) && id.chars().all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_');
    if ok { Ok(id) } else { Err(AppError::invalid("invalid id")) }
}

fn endpoint(base: &Url, segments: &[&str]) -> AppResult<Url> {
    let mut url = base.clone();
    url.path_segments_mut()
        .map_err(|_| AppError::invalid("the MAD server URL is not valid"))?
        .pop_if_empty()
        .extend(segments);
    Ok(url)
}

/// Accepts a relayed event only if it is a JSON object of a known type.
fn relay_event(data: &str) -> Option<Value> {
    if data.len() > MAX_EVENT {
        return None;
    }
    let v: Value = serde_json::from_str(data).ok()?;
    let kind = v.get("type")?.as_str()?;
    RELAYED.contains(&kind).then_some(v)
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub enum RemoteState {
    /// MAD runs on this machine.
    Off,
    Connecting,
    Connected,
    Offline,
    Unauthorized,
    NoToken,
    BadUrl,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct RemoteStatus {
    pub state: RemoteState,
    /// Server address (without credentials) while enabled.
    pub url: Option<String>,
    /// "Name · Department" of the employee the token belongs to, once connected.
    pub who: Option<String>,
}

impl RemoteStatus {
    fn new(state: RemoteState, url: Option<&Url>) -> Self {
        Self { state, url: url.map(|u| u.as_str().trim_end_matches('/').to_string()), who: None }
    }
}

struct Conn {
    base: Url,
    token: String,
}

impl Conn {
    fn fingerprint(&self) -> u64 {
        let mut h = DefaultHasher::new();
        self.base.as_str().hash(&mut h);
        self.token.hash(&mut h);
        h.finish()
    }
}

enum CallError {
    Unauthorized,
    Other(AppError),
}

impl From<CallError> for AppError {
    fn from(e: CallError) -> Self {
        match e {
            CallError::Unauthorized => AppError::invalid("the MAD server rejected the token: check it in Settings"),
            CallError::Other(e) => e,
        }
    }
}

fn status_error(status: u16, body: &str) -> CallError {
    match status {
        401 | 403 => CallError::Unauthorized,
        404 => CallError::Other(AppError::NotFound(error_message(body))),
        400..=499 => CallError::Other(AppError::Invalid(format!("MAD server: {}", error_message(body)))),
        _ => CallError::Other(AppError::Internal(format!("MAD server error {status}"))),
    }
}

fn network(e: &reqwest::Error) -> CallError {
    CallError::Other(AppError::Internal(format!("MAD server: {}", network_message(e))))
}

fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

pub struct Remote {
    http: reqwest::Client,
    stream_http: reqwest::Client,
    secrets: Arc<Secrets>,
    server: ServerSource,
    emit: RawEmitter,
    relay: Mutex<Option<(u64, CancellationToken)>>,
    status: Mutex<RemoteStatus>,
}

impl Remote {
    pub fn new(secrets: Arc<Secrets>, server: ServerSource, emit: RawEmitter) -> AppResult<Arc<Self>> {
        let build = |total: Option<Duration>| {
            let mut b = reqwest::Client::builder()
                .redirect(reqwest::redirect::Policy::none())
                .connect_timeout(Duration::from_secs(10));
            if let Some(t) = total {
                b = b.timeout(t);
            }
            b.build().map_err(|_| AppError::Internal("could not create the HTTP client".into()))
        };
        Ok(Arc::new(Self {
            http: build(Some(Duration::from_secs(120)))?,
            stream_http: build(None)?,
            secrets,
            server,
            emit,
            relay: Mutex::new(None),
            status: Mutex::new(RemoteStatus::new(RemoteState::Off, None)),
        }))
    }

    /// Whether MAD commands go to the server.
    pub fn enabled(&self) -> bool {
        (self.server)().enabled
    }

    pub fn status(&self) -> RemoteStatus {
        lock(&self.status).clone()
    }

    fn set_status(&self, status: RemoteStatus) {
        let changed = {
            let mut current = lock(&self.status);
            let changed = *current != status;
            *current = status.clone();
            changed
        };
        if changed && let Ok(Value::Object(mut map)) = serde_json::to_value(&status) {
            map.insert("type".into(), json!("remote"));
            (self.emit)(Value::Object(map));
        }
    }

    fn conn(&self) -> Result<Option<Conn>, RemoteStatus> {
        let s = (self.server)();
        if !s.enabled {
            return Ok(None);
        }
        let base = base_url(&s.url).map_err(|_| RemoteStatus::new(RemoteState::BadUrl, None))?;
        match self.secrets.get(SecretKey::MadServerToken) {
            Some(token) => Ok(Some(Conn { base, token })),
            None => Err(RemoteStatus::new(RemoteState::NoToken, Some(&base))),
        }
    }

    fn require(&self) -> AppResult<Conn> {
        match self.conn() {
            Ok(Some(c)) => Ok(c),
            Ok(None) => Err(AppError::invalid("the MAD server is not enabled")),
            Err(s) if s.state == RemoteState::NoToken => {
                Err(AppError::invalid("add your MAD server token in Settings"))
            }
            Err(_) => Err(AppError::invalid("the MAD server URL is not valid")),
        }
    }

    // ---- requests ----------------------------------------------------------------------

    pub async fn get(&self, segments: &[&str]) -> AppResult<Value> {
        self.call(Method::GET, segments, None).await
    }

    pub async fn post(&self, segments: &[&str], body: Value) -> AppResult<Value> {
        self.call(Method::POST, segments, Some(body)).await
    }

    pub async fn delete(&self, segments: &[&str]) -> AppResult<Value> {
        self.call(Method::DELETE, segments, None).await
    }

    async fn call(&self, method: Method, segments: &[&str], body: Option<Value>) -> AppResult<Value> {
        let conn = self.require()?;
        let result = self.send(&conn, method, segments, body).await;
        if matches!(result, Err(CallError::Unauthorized)) {
            self.set_status(RemoteStatus::new(RemoteState::Unauthorized, Some(&conn.base)));
        }
        Ok(result?)
    }

    async fn send(&self, conn: &Conn, method: Method, segments: &[&str], body: Option<Value>) -> Result<Value, CallError> {
        let url = endpoint(&conn.base, segments).map_err(CallError::Other)?;
        let mut req = self.http.request(method, url).bearer_auth(&conn.token);
        if let Some(b) = body {
            req = req.json(&b);
        }
        let response = req.send().await.map_err(|e| network(&e))?;
        let status = response.status().as_u16();
        let mut bytes: Vec<u8> = Vec::new();
        let mut stream = response.bytes_stream();
        while let Some(chunk) = stream.next().await {
            bytes.extend_from_slice(&chunk.map_err(|e| network(&e))?);
            if bytes.len() > MAX_BODY {
                return Err(CallError::Other(AppError::Data("MAD server response too large".into())));
            }
        }
        if !(200..300).contains(&status) {
            return Err(status_error(status, &String::from_utf8_lossy(&bytes)));
        }
        serde_json::from_slice(&bytes)
            .map_err(|_| CallError::Other(AppError::Data("invalid response from the MAD server".into())))
    }

    // ---- event relay -------------------------------------------------------------------

    /// Starts, restarts or stops the event relay to match the settings and the token.
    /// Call it at startup and whenever either changes.
    pub fn sync(self: &Arc<Self>) {
        let conn = self.conn();
        let wanted = match &conn {
            Ok(Some(c)) => Some(c.fingerprint()),
            _ => None,
        };
        {
            let mut relay = lock(&self.relay);
            if relay.as_ref().map(|(k, _)| *k) == wanted && wanted.is_some() {
                return;
            }
            if let Some((_, token)) = relay.take() {
                token.cancel();
            }
            if let (Some(key), Ok(Some(c))) = (wanted, conn.as_ref()) {
                let token = CancellationToken::new();
                *relay = Some((key, token.clone()));
                let this = self.clone();
                let c = Conn { base: c.base.clone(), token: c.token.clone() };
                tauri::async_runtime::spawn(async move { this.run(c, token).await });
                return;
            }
        }
        match conn {
            Ok(_) => self.set_status(RemoteStatus::new(RemoteState::Off, None)),
            Err(status) => self.set_status(status),
        }
    }

    /// Stops the relay (app exit, tests).
    pub fn stop(&self) {
        if let Some((_, token)) = lock(&self.relay).take() {
            token.cancel();
        }
    }

    async fn run(self: Arc<Self>, conn: Conn, cancel: CancellationToken) {
        let mut backoff = 1;
        loop {
            self.set_status(RemoteStatus::new(RemoteState::Connecting, Some(&conn.base)));
            let outcome = self.session(&conn, &cancel).await;
            if cancel.is_cancelled() {
                return;
            }
            let wait = match outcome {
                Session::Unauthorized => {
                    self.set_status(RemoteStatus::new(RemoteState::Unauthorized, Some(&conn.base)));
                    UNAUTHORIZED_RETRY_SECS
                }
                Session::Ended { was_connected } => {
                    if was_connected {
                        backoff = 1;
                    }
                    self.set_status(RemoteStatus::new(RemoteState::Offline, Some(&conn.base)));
                    let wait = backoff;
                    backoff = (backoff * 2).min(MAX_BACKOFF_SECS);
                    wait
                }
            };
            tokio::select! {
                _ = tokio::time::sleep(Duration::from_secs(wait)) => {}
                _ = cancel.cancelled() => return,
            }
        }
    }

    async fn session(&self, conn: &Conn, cancel: &CancellationToken) -> Session {
        let me = tokio::select! {
            r = self.send(conn, Method::GET, &["v1", "me"], None) => r,
            _ = cancel.cancelled() => return Session::Ended { was_connected: false },
        };
        let who = match me {
            Ok(v) => who(&v),
            Err(CallError::Unauthorized) => return Session::Unauthorized,
            Err(_) => return Session::Ended { was_connected: false },
        };
        let Ok(url) = endpoint(&conn.base, &["v1", "events"]) else {
            return Session::Ended { was_connected: false };
        };
        let request = self
            .stream_http
            .get(url)
            .bearer_auth(&conn.token)
            .header(reqwest::header::ACCEPT, "text/event-stream");
        let response = tokio::select! {
            r = request.send() => r,
            _ = cancel.cancelled() => return Session::Ended { was_connected: false },
        };
        let Ok(response) = response else { return Session::Ended { was_connected: false } };
        match response.status().as_u16() {
            200..=299 => {}
            401 | 403 => return Session::Unauthorized,
            _ => return Session::Ended { was_connected: false },
        }
        let mut status = RemoteStatus::new(RemoteState::Connected, Some(&conn.base));
        status.who = who;
        self.set_status(status);

        let mut parser = SseParser::new();
        let mut stream = response.bytes_stream();
        loop {
            let next = tokio::select! {
                n = tokio::time::timeout(IDLE, stream.next()) => n,
                _ = cancel.cancelled() => break,
            };
            let Ok(Some(Ok(chunk))) = next else { break };
            for event in parser.feed(&chunk) {
                if let Some(v) = relay_event(&event.data) {
                    (self.emit)(v);
                }
            }
            if parser.pending_len() > MAX_EVENT {
                log::warn!("MAD server event too large; reconnecting");
                break;
            }
        }
        Session::Ended { was_connected: true }
    }
}

enum Session {
    Unauthorized,
    Ended { was_connected: bool },
}

fn who(me: &Value) -> Option<String> {
    let name = me.get("name").and_then(Value::as_str).unwrap_or_default().trim();
    let dept = me.get("department").and_then(Value::as_str).unwrap_or_default().trim();
    let text = match (name.is_empty(), dept.is_empty()) {
        (true, _) => return None,
        (false, true) => name.to_string(),
        (false, false) => format!("{name} · {dept}"),
    };
    Some(text.chars().take(200).collect())
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    use tokio::net::TcpListener;

    #[test]
    fn base_url_rules() {
        assert!(base_url("https://mad.example.com").is_ok());
        assert!(base_url("https://mad.example.com/api/").is_ok());
        assert!(base_url("http://127.0.0.1:8080").is_ok());
        assert!(base_url("http://localhost:8080").is_ok());
        assert!(base_url("http://[::1]:8080").is_ok());
        assert!(base_url("http://10.0.0.5:8080").is_err());
        assert!(base_url("https://user:pw@mad.example.com").is_err());
        assert!(base_url("https://mad.example.com/?x=1").is_err());
        assert!(base_url("ftp://mad.example.com").is_err());
        assert!(base_url("mad.example.com").is_err());
    }

    #[test]
    fn endpoints_keep_the_base_path_and_encode_segments() {
        let base = base_url("https://mad.example.com/api/").unwrap();
        assert_eq!(endpoint(&base, &["v1", "goals"]).unwrap().as_str(), "https://mad.example.com/api/v1/goals");
        assert_eq!(endpoint(&base, &["v1", "a/b?c"]).unwrap().as_str(), "https://mad.example.com/api/v1/a%2Fb%3Fc");
        assert!(safe_segment("g-123_abc").is_ok());
        assert!(safe_segment("../etc").is_err());
        assert!(safe_segment("").is_err());
    }

    #[test]
    fn relays_only_known_event_objects() {
        assert!(relay_event(r#"{"type":"goal","goal":{}}"#).is_some());
        assert!(relay_event(r#"{"type":"remote","state":"off"}"#).is_none());
        assert!(relay_event(r#"{"type":"settings"}"#).is_none());
        assert!(relay_event("[1,2]").is_none());
        assert!(relay_event("not json").is_none());
    }

    #[test]
    fn errors_never_carry_the_token() {
        let e: AppError = status_error(401, "bad token mad_abcdefghijklmnop").into();
        assert!(!e.to_string().contains("mad_abc"));
        let e: AppError = status_error(422, r#"{"detail":"echo mad_abcdefghijklmnop"}"#).into();
        assert!(!e.to_string().contains("abcdefghijklmnop"), "{e}");
        assert!(matches!(AppError::from(status_error(404, r#"{"detail":"goal not found"}"#)), AppError::NotFound(_)));
    }

    #[test]
    fn who_formats_name_and_department() {
        assert_eq!(who(&json!({"name": "Ana", "department": "Finanzas"})).as_deref(), Some("Ana · Finanzas"));
        assert_eq!(who(&json!({"name": "Ana", "department": ""})).as_deref(), Some("Ana"));
        assert_eq!(who(&json!({})), None);
    }

    /// A one-request-per-connection HTTP server that answers from a script by path and
    /// records the requests it saw.
    async fn fake_server(routes: Vec<(&'static str, u16, &'static str, String)>) -> (String, Arc<Mutex<Vec<String>>>) {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let seen = Arc::new(Mutex::new(Vec::new()));
        let log = seen.clone();
        tokio::spawn(async move {
            loop {
                let Ok((mut sock, _)) = listener.accept().await else { return };
                let routes = routes.clone();
                let log = log.clone();
                tokio::spawn(async move {
                    let mut buf = Vec::new();
                    let mut tmp = [0u8; 4096];
                    loop {
                        let n = sock.read(&mut tmp).await.unwrap_or(0);
                        if n == 0 {
                            break;
                        }
                        buf.extend_from_slice(&tmp[..n]);
                        let text = String::from_utf8_lossy(&buf).to_string();
                        if let Some(head_end) = text.find("\r\n\r\n") {
                            let len = text
                                .lines()
                                .find_map(|l| l.to_ascii_lowercase().strip_prefix("content-length:").map(|v| v.trim().parse::<usize>().unwrap_or(0)))
                                .unwrap_or(0);
                            if buf.len() >= head_end + 4 + len {
                                break;
                            }
                        }
                    }
                    let request = String::from_utf8_lossy(&buf).to_string();
                    let path = request.split_whitespace().nth(1).unwrap_or("").to_string();
                    lock(&log).push(request);
                    let (status, ctype, body) = routes
                        .iter()
                        .find(|(p, ..)| *p == path)
                        .map(|(_, s, c, b)| (*s, *c, b.clone()))
                        .unwrap_or((404, "application/json", r#"{"detail":"not found"}"#.into()));
                    let head = format!(
                        "HTTP/1.1 {status} X\r\ncontent-type: {ctype}\r\ncontent-length: {}\r\nconnection: close\r\n\r\n",
                        body.len()
                    );
                    let _ = sock.write_all(head.as_bytes()).await;
                    let _ = sock.write_all(body.as_bytes()).await;
                    let _ = sock.shutdown().await;
                });
            }
        });
        (format!("http://127.0.0.1:{}", addr.port()), seen)
    }

    fn remote(url: &str, token: Option<&str>) -> (Arc<Remote>, Arc<Mutex<Vec<Value>>>) {
        let secrets = Arc::new(Secrets::memory());
        if let Some(t) = token {
            secrets.set(SecretKey::MadServerToken, t).unwrap();
        }
        let settings = ServerSettings { enabled: true, url: url.to_string() };
        let events = Arc::new(Mutex::new(Vec::new()));
        let sink = events.clone();
        let r = Remote::new(secrets, Arc::new(move || settings.clone()), Arc::new(move |v| lock(&sink).push(v))).unwrap();
        (r, events)
    }

    #[tokio::test]
    async fn proxies_calls_with_the_bearer_token() {
        let (url, seen) = fake_server(vec![
            ("/v1/goals", 200, "application/json", r#"{"id":"g-1"}"#.into()),
            ("/v1/goals/g-1", 404, "application/json", r#"{"detail":"goal not found"}"#.into()),
        ])
        .await;
        let (r, _) = remote(&url, Some("mad_token_123456"));
        let v = r.post(&["v1", "goals"], json!({"text": "hola"})).await.unwrap();
        assert_eq!(v["id"], "g-1");
        let first = lock(&seen)[0].clone();
        assert!(first.starts_with("POST /v1/goals "));
        assert!(first.to_ascii_lowercase().contains("authorization: bearer mad_token_123456"));
        assert!(first.contains(r#""text":"hola""#));
        assert!(matches!(r.get(&["v1", "goals", "g-1"]).await, Err(AppError::NotFound(_))));
    }

    #[tokio::test]
    async fn missing_token_or_rejected_token_is_reported() {
        let (url, _) = fake_server(vec![("/v1/agents", 401, "application/json", r#"{"detail":"invalid"}"#.into())]).await;
        let (r, _) = remote(&url, None);
        assert!(r.get(&["v1", "agents"]).await.unwrap_err().to_string().contains("token"));
        let (r, events) = remote(&url, Some("mad_wrong_token_1"));
        let e = r.get(&["v1", "agents"]).await.unwrap_err().to_string();
        assert!(e.contains("rejected") && !e.contains("mad_wrong"));
        assert_eq!(r.status().state, RemoteState::Unauthorized);
        assert_eq!(lock(&events).last().unwrap()["type"], "remote");
    }

    #[tokio::test]
    async fn relays_server_events_and_reports_connection() {
        let sse = ": connected\n\n\
                   data: {\"type\":\"goal\",\"goal\":{\"id\":\"g-1\"}}\n\n\
                   data: {\"type\":\"settings\",\"evil\":true}\n\n\
                   data: {\"type\":\"answerDelta\",\"goalId\":\"g-1\",\"text\":\"ho\"}\n\n"
            .to_string();
        let (url, _) = fake_server(vec![
            ("/v1/me", 200, "application/json", r#"{"name":"Ana","department":"Finanzas"}"#.into()),
            ("/v1/events", 200, "text/event-stream", sse),
        ])
        .await;
        let (r, events) = remote(&url, Some("mad_token_123456"));
        let token = CancellationToken::new();
        let conn = r.conn().unwrap().unwrap();
        let outcome = r.session(&conn, &token).await;
        assert!(matches!(outcome, Session::Ended { was_connected: true }));
        let got = lock(&events).clone();
        let types: Vec<&str> = got.iter().filter_map(|v| v["type"].as_str()).collect();
        assert_eq!(types, ["remote", "goal", "answerDelta"]);
        assert_eq!(got[0]["state"], "connected");
        assert_eq!(got[0]["who"], "Ana · Finanzas");
        assert!(!got.iter().any(|v| v.to_string().contains("mad_token")));
    }

    /// Contract test against a running MAD server, e.g. `server/tests/devserver.py`:
    ///   $env:MADI_LIVE_MAD_URL = "http://127.0.0.1:8765"; $env:MADI_LIVE_MAD_TOKEN = "<demo token>"
    ///   cargo test -p madi live_server -- --ignored --nocapture
    #[tokio::test]
    #[ignore = "needs a running MAD server"]
    async fn live_server_roundtrip() {
        let url = std::env::var("MADI_LIVE_MAD_URL").unwrap();
        let token = std::env::var("MADI_LIVE_MAD_TOKEN").unwrap();
        let (r, events) = remote(&url, Some(&token));
        let cancel = CancellationToken::new();
        tokio::spawn(r.clone().run(r.conn().unwrap().unwrap(), cancel.clone()));
        let wait_for = |pred: Box<dyn Fn(&Value) -> bool>| {
            let events = events.clone();
            async move {
                for _ in 0..200 {
                    if let Some(v) = lock(&events).iter().find(|v| pred(v)) {
                        return v.clone();
                    }
                    tokio::time::sleep(Duration::from_millis(50)).await;
                }
                panic!("timed out; events: {:?}", lock(&events));
            }
        };
        wait_for(Box::new(|v| v["type"] == "remote" && v["state"] == "connected")).await;
        println!("connected as {}", r.status().who.unwrap_or_default());

        let agents = r.get(&["v1", "agents"]).await.unwrap();
        assert!(agents.as_array().unwrap().iter().any(|a| a["id"] == "retriever"));
        let kb = r.get(&["v1", "kb"]).await.unwrap();
        println!("kb: {kb}");
        let hits = r.post(&["v1", "kb", "search"], json!({"query": "aprobaciones", "k": 3})).await.unwrap();
        assert!(!hits.as_array().unwrap().is_empty());

        let body = json!({"text": "¿Cómo aprueba permisos MADI?", "attachments": [], "autonomy": "advisor", "locale": "es"});
        let id = r.post(&["v1", "goals"], body).await.unwrap()["id"].as_str().unwrap().to_string();
        let gid = id.clone();
        wait_for(Box::new(move |v| v["type"] == "goal" && v["goal"]["id"] == gid.as_str() && v["goal"]["state"] == "proposed")).await;
        r.post(&["v1", "goals", &id, "execute"], json!({})).await.unwrap();
        let gid = id.clone();
        let done = wait_for(Box::new(move |v| v["type"] == "done" && v["goalId"] == gid.as_str())).await;
        println!("done: {done}");
        assert_eq!(done["state"], "done");
        assert!(done["answer"].as_str().unwrap().contains("[S1]"));

        let goal = r.get(&["v1", "goals", &id]).await.unwrap();
        assert!(goal.get("ownerId").is_none());
        assert_eq!(goal["tasks"].as_array().unwrap().iter().filter(|t| t["kind"] == "planned").count(), 3);
        let audit = r.get(&["v1", "goals", &id, "audit"]).await.unwrap();
        assert!(audit.as_array().unwrap().iter().any(|e| e["kind"] == "guard" || e["kind"] == "plan"));
        let art = goal["artifacts"].as_array().unwrap();
        if let Some(a) = art.first() {
            let text = r.get(&["v1", "goals", &id, "artifacts", a["id"].as_str().unwrap()]).await.unwrap();
            assert!(text["text"].is_string());
        }
        let pending = r.get(&["v1", "pending"]).await.unwrap();
        assert!(pending["approvals"].is_array());
        assert!(!r.post(&["v1", "approvals", "ap-none"], json!({"allow": true})).await.unwrap()["ok"].as_bool().unwrap());
        let types: std::collections::BTreeSet<String> =
            lock(&events).iter().filter_map(|v| v["type"].as_str().map(str::to_string)).collect();
        println!("event types: {types:?}");
        for t in ["plan", "task", "log", "cost", "evidence", "answerDelta", "done"] {
            assert!(types.contains(t), "missing {t}");
        }
        r.delete(&["v1", "goals", &id]).await.unwrap();
        assert!(matches!(r.get(&["v1", "goals", &id]).await, Err(AppError::NotFound(_))));
        cancel.cancel();
    }
}
