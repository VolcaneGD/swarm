use serde_json::{Value, json};
use std::path::Path;
use swarm_core::{
    CredentialCandidate,
    protocol::{Fault, Request},
};

/// Inspect the selected session through the existing runtime only. Never launch it
/// or create a credential store while probing an uninitialized data directory.
pub fn check(root: &Path, alias: Option<&str>, project: Option<&str>) -> Result<Value, Fault> {
    let runtime = swarm_runtime::lifecycle::status(root)?;
    let state = runtime["state"].as_str().unwrap_or("unknown");
    let session = match alias {
        None => session_result("not_selected", None),
        Some(alias) => inspect_session(root, alias, project, state),
    };
    Ok(json!({
        "runtime": {"state": state},
        "data_root": root.to_string_lossy(),
        "session": session
    }))
}

fn session_result(state: &str, expires_at: Option<&str>) -> Value {
    json!({"state": state, "expires_at": expires_at})
}

fn inspect_session(root: &Path, alias: &str, project: Option<&str>, runtime: &str) -> Value {
    let directory = root.join("client-credentials");
    match directory.try_exists() {
        Ok(false) => return session_result("missing", None),
        Err(_) => return session_result("unavailable", None),
        Ok(true) => {}
    }
    let store = match swarm_platform::CredentialStore::open(&directory) {
        Ok(store) => store,
        Err(_) => return session_result("unavailable", None),
    };
    let bytes = match store.get(alias) {
        Ok(Some(bytes)) => bytes,
        Ok(None) => return session_result("missing", None),
        Err(_) => return session_result("invalid", None),
    };
    let candidate = match crate::candidate_from_bytes(&bytes) {
        Ok(candidate) => candidate,
        Err(_) => return session_result("invalid", None),
    };
    let CredentialCandidate::Ai {
        project_id,
        session_token,
        ..
    } = candidate
    else {
        return session_result("invalid", None);
    };
    if session_token.trim().is_empty() {
        return session_result("invalid", None);
    }
    if project.is_some_and(|selected| selected != project_id) {
        return session_result("project_mismatch", None);
    }
    if runtime != "running" {
        return session_result("unverified", None);
    }
    let mut stream = match swarm_runtime::lifecycle::connect_existing(root) {
        Ok(stream) => stream,
        Err(_) => return session_result("unavailable", None),
    };
    let timeout = std::time::Duration::from_secs(3);
    stream.set_io_timeout(timeout);
    stream.set_deadline(timeout);
    let request = Request {
        operation: "identity.status".into(),
        auth: Some(session_token),
        args: json!({}),
        context: json!({}),
        request_id: None,
    };
    if swarm_ipc::write_request(&mut stream, &request).is_err() {
        return session_result("unavailable", None);
    }
    let response = match swarm_ipc::read_response(&mut stream) {
        Ok(response) if response.schema_version == 1 => response,
        _ => return session_result("unavailable", None),
    };
    if !response.ok {
        return if response
            .error
            .as_ref()
            .is_some_and(|e| e.code == "AUTHENTICATION_REQUIRED")
        {
            session_result("invalid_or_expired", None)
        } else {
            session_result("unavailable", None)
        };
    }
    match response
        .data
        .as_ref()
        .and_then(|d| d.get("expires_at"))
        .and_then(Value::as_str)
    {
        Some(expires_at) => session_result("valid", Some(expires_at)),
        None => session_result("unavailable", None),
    }
}

pub fn render(data: &Value) -> String {
    let runtime = data["runtime"]["state"].as_str().unwrap_or("unknown");
    let root = data["data_root"].as_str().unwrap_or("unknown");
    let session = data["session"]["state"].as_str().unwrap_or("unknown");
    let expires = data["session"]["expires_at"].as_str().unwrap_or("unknown");
    format!("Runtime: {runtime}\nData root: {root}\nAI session: {session}\nExpires at: {expires}\n")
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::ffi::OsString;

    #[test]
    fn missing_root_is_not_created_by_health_check() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path().join("absent");
        let result = check(&root, Some("agent"), None).unwrap();
        assert_eq!(result["runtime"]["state"], "not_running");
        assert_eq!(result["session"]["state"], "missing");
        assert!(result["session"]["expires_at"].is_null());
        assert!(!root.exists());
        assert_eq!(
            check(&root, None, None).unwrap()["session"]["state"],
            "not_selected"
        );
    }

    #[test]
    fn parser_accepts_optional_session_and_rejects_unrelated_options() {
        let parse = |args: &[&str], session: Option<&str>| {
            let args: Vec<OsString> = args.iter().map(|arg| OsString::from(*arg)).collect();
            crate::parse_args_with_env(&args, &mut &b""[..], None, session)
        };
        let result = parse(
            &[
                "--data-dir",
                "fixture",
                "--session",
                "explicit",
                "health",
                "check",
            ],
            Some("env"),
        )
        .unwrap();
        assert!(
            matches!(result, crate::Command::HealthCheck { alias: Some(ref a), .. } if a == "explicit")
        );
        assert!(
            parse(
                &[
                    "--data-dir",
                    "fixture",
                    "--session",
                    "bad/key",
                    "health",
                    "check"
                ],
                None
            )
            .is_err()
        );
        assert!(
            parse(
                &[
                    "--data-dir",
                    "fixture",
                    "--name",
                    "extra",
                    "health",
                    "check"
                ],
                None
            )
            .is_err()
        );
    }

    #[cfg(windows)]
    #[test]
    fn malformed_or_wrong_project_credentials_are_never_exposed() {
        let temp = tempfile::tempdir().unwrap();
        let store =
            swarm_platform::CredentialStore::open(&temp.path().join("client-credentials")).unwrap();
        store.put("bad", b"not-json-secret").unwrap();
        store.put("agent", br#"{"kind":"ai","id":"a","project_id":"p","session_id":"s","session_token":"private-token","resume_secret":"private-resume"}"#).unwrap();
        let invalid = check(temp.path(), Some("bad"), None).unwrap();
        let mismatch = check(temp.path(), Some("agent"), Some("other")).unwrap();
        let unverified = check(temp.path(), Some("agent"), Some("p")).unwrap();
        assert_eq!(invalid["session"]["state"], "invalid");
        assert_eq!(mismatch["session"]["state"], "project_mismatch");
        assert_eq!(unverified["session"]["state"], "unverified");
        for result in [invalid, mismatch, unverified] {
            let output = result.to_string() + &render(&result);
            assert!(!output.contains("private-token"));
            assert!(!output.contains("private-resume"));
            assert!(!output.contains("not-json-secret"));
        }
    }
}
