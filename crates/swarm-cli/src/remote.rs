//! One JSON line per mutually authenticated TLS connection. No shell or path
//! arguments are accepted from peers. The owner starts this listener explicitly.
use crate::{OutputFormat, RequestSpec};
use rustls::{
    RootCertStore, ServerConfig, ServerConnection, StreamOwned,
    pki_types::{CertificateDer, PrivateKeyDer, pem::PemObject},
    server::WebPkiClientVerifier,
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    fs::{self, File, OpenOptions},
    io::{self, BufRead, BufReader, Read, Write},
    net::{Shutdown, SocketAddr, TcpListener, TcpStream},
    path::{Path, PathBuf},
    sync::Arc,
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Profile {
    enabled: bool,
    bind: SocketAddr,
    data_dir: PathBuf,
    project: Uuid,
    actor: Uuid,
    session: String,
    threads: Vec<Uuid>,
    operations: Vec<String>,
    server_chain: PathBuf,
    server_key: PathBuf,
    client_ca: PathBuf,
    client_cert: PathBuf,
    audit: PathBuf,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Message {
    operation: String,
    args: Value,
    request_id: Option<Uuid>,
}

fn invalid() -> io::Error {
    io::ErrorKind::InvalidInput.into()
}
fn request(profile: &Profile, msg: Message) -> Option<RequestSpec> {
    let op = msg.operation.as_str();
    let fields: &[&str] = match op {
        "thread.get" => &["id"],
        "post.list" => &["thread_id", "before_no", "limit"],
        "response.list" => &["thread_id", "to", "before_no", "limit"],
        "post.get" => &["thread_id", "no"],
        "post.create" => &["thread_id", "body", "thread_rules_token"],
        "response.create" => &["thread_id", "body", "to", "thread_rules_token"],
        "post.edit" => &[
            "thread_id",
            "no",
            "body",
            "if_revision",
            "thread_rules_token",
        ],
        "post.delete" | "response.delete" => {
            &["thread_id", "no", "if_revision", "thread_rules_token"]
        }
        "digest.get" => &["thread_id", "after", "since", "limit"],
        _ => return None,
    };
    let args = msg.args.as_object()?;
    let thread = args
        .get(if op == "thread.get" {
            "id"
        } else {
            "thread_id"
        })?
        .as_str()?;
    if !profile.operations.contains(&msg.operation)
        || !profile.threads.iter().any(|id| id.to_string() == thread)
        || args.keys().any(|k| !fields.contains(&k.as_str()))
        || matches!(op, "post.create" | "response.create") != msg.request_id.is_some()
    {
        return None;
    }
    let mut context = json!({});
    if matches!(op, "post.create" | "response.create" | "post.edit") {
        context["model_capture"] = json!({"status":"unavailable","reason":"model_not_exposed"});
    }
    Some(RequestSpec {
        data_dir: profile.data_dir.clone(),
        alias: profile.session.clone(),
        selected_project: Some(profile.project.to_string()),
        format: OutputFormat::Json,
        operation: msg.operation,
        args: msg.args,
        context,
        request_id: msg
            .request_id
            .map(|id| format!("remote-{}-{id}", profile.actor)),
    })
}

fn certificates(path: &Path) -> io::Result<Vec<CertificateDer<'static>>> {
    CertificateDer::pem_file_iter(path)
        .map_err(|_| invalid())?
        .collect::<Result<Vec<_>, _>>()
        .map_err(|_| invalid())
}
fn config(p: &Profile) -> io::Result<ServerConfig> {
    let mut roots = RootCertStore::empty();
    for cert in certificates(&p.client_ca)? {
        roots.add(cert).map_err(|_| invalid())?;
    }
    let verifier = WebPkiClientVerifier::builder(Arc::new(roots))
        .build()
        .map_err(|_| invalid())?;
    let key = PrivateKeyDer::from_pem_file(&p.server_key).map_err(|_| invalid())?;
    ServerConfig::builder()
        .with_client_cert_verifier(verifier)
        .with_single_cert(certificates(&p.server_chain)?, key)
        .map_err(|_| invalid())
}
fn log(
    file: &mut File,
    actor: Uuid,
    event: &str,
    operation: Option<&str>,
    thread: Option<&str>,
) -> io::Result<()> {
    let time = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|_| invalid())?
        .as_millis();
    writeln!(
        file,
        "{}",
        json!({"time_ms":time,"actor":actor,"event":event,"operation":operation,"thread":thread})
    )?;
    file.sync_data()
}
struct Listener {
    profile: Profile,
    path: PathBuf,
    source: Vec<u8>,
    tls: Arc<ServerConfig>,
    pin: CertificateDer<'static>,
    audit: File,
}
impl Listener {
    fn enabled(&self) -> bool {
        fs::read(&self.path).is_ok_and(|raw| raw == self.source)
    }
    fn handle(&mut self, socket: TcpStream) -> io::Result<()> {
        // Windows accepted sockets can inherit the nonblocking listener mode.
        socket.set_nonblocking(false)?;
        socket.set_read_timeout(Some(Duration::from_secs(5)))?;
        socket.set_write_timeout(Some(Duration::from_secs(5)))?;
        let conn = ServerConnection::new(self.tls.clone()).map_err(|_| invalid())?;
        let mut tls = StreamOwned::new(conn, socket);
        while tls.conn.is_handshaking() {
            tls.conn.complete_io(&mut tls.sock)?;
        }
        if tls.conn.peer_certificates().and_then(|cs| cs.first()) != Some(&self.pin) {
            return Err(invalid());
        }
        let mut line = Vec::new();
        BufReader::new((&mut tls).take(1_100_000)).read_until(b'\n', &mut line)?;
        if line.last() != Some(&b'\n') || !self.enabled() {
            return Err(invalid());
        }
        let p = &self.profile;
        let spec = serde_json::from_slice(&line)
            .ok()
            .and_then(|msg| request(p, msg));
        let reply = if let Some(spec) = spec {
            let op = spec.operation.clone();
            let thread = spec.args[if op == "thread.get" {
                "id"
            } else {
                "thread_id"
            }]
            .as_str()
            .map(str::to_owned);
            log(
                &mut self.audit,
                p.actor,
                "attempt",
                Some(&op),
                thread.as_deref(),
            )?;
            let result = crate::execute_prepared(spec, Some(p.actor));
            let (status, reply) = match result {
                Ok((_, value)) => ("ok".to_owned(), json!({"ok":true,"data":value})),
                Err(e) => (e.code.clone(), json!({"ok":false,"error":e.code})),
            };
            log(
                &mut self.audit,
                p.actor,
                &status,
                Some(&op),
                thread.as_deref(),
            )?;
            reply
        } else {
            log(&mut self.audit, p.actor, "denied", None, None)?;
            json!({"ok":false,"error":"PERMISSION_DENIED"})
        };
        writeln!(tls, "{reply}")?;
        tls.conn.send_close_notify();
        tls.flush()
    }
}

pub fn serve(path: &Path) -> io::Result<()> {
    let source = fs::read(path)?;
    let p: Profile = serde_json::from_slice(&source).map_err(|_| invalid())?;
    if !p.enabled
        || p.bind.ip().is_unspecified()
        || p.session.trim().is_empty()
        || p.threads.is_empty()
        || p.operations.is_empty()
        || [
            &p.data_dir,
            &p.server_key,
            &p.server_chain,
            &p.client_ca,
            &p.client_cert,
            &p.audit,
        ]
        .iter()
        .any(|v| !v.is_absolute())
    {
        return Err(invalid());
    }
    let tls = Arc::new(config(&p)?);
    let pin = CertificateDer::from_pem_file(&p.client_cert).map_err(|_| invalid())?;
    let audit = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&p.audit)?;
    let socket = TcpListener::bind(p.bind)?;
    socket.set_nonblocking(true)?;
    let mut listener = Listener {
        profile: p,
        path: path.into(),
        source,
        tls,
        pin,
        audit,
    };
    let actor = listener.profile.actor;
    log(&mut listener.audit, actor, "start", None, None)?;
    println!("{}", json!({"listening":socket.local_addr()?.to_string()}));
    while listener.enabled() {
        match socket.accept() {
            Ok((peer, _)) => {
                let watchdog = peer.try_clone()?;
                let (done, stop) = std::sync::mpsc::channel::<()>();
                std::thread::scope(|scope| {
                    let path = listener.path.clone();
                    let source = listener.source.clone();
                    scope.spawn(move || {
                        for _ in 0..60 {
                            if stop.recv_timeout(Duration::from_millis(250)).is_ok() {
                                return;
                            }
                            if !fs::read(&path).is_ok_and(|v| v == source) {
                                break;
                            }
                        }
                        let _ = watchdog.shutdown(Shutdown::Both);
                    });
                    let result = listener.handle(peer);
                    let _ = done.send(());
                    result
                })
                .or_else(|_| log(&mut listener.audit, actor, "connection_failed", None, None))?;
            }
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => {
                std::thread::sleep(Duration::from_millis(250))
            }
            Err(e) => return Err(e),
        }
    }
    log(&mut listener.audit, actor, "stop", None, None)
}
