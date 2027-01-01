use super::*;
use std::io::Write;
use std::process::{Command, Stdio};

#[derive(Default)]
pub struct Selection(Mutex<Option<PathBuf>>);

#[cfg(test)]
#[test]
fn settings_bridge_round_trips_local_agents_and_rejects_stale_edits() {
    use serde_json::json;
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let path = root.join("設定.json");
    let initial = bridge(&path, root, json!({"action":"load"})).unwrap();
    assert!(initial["draft"]["agents"].as_array().unwrap().is_empty());
    let save = json!({"action":"save", "revision":null, "draft":{
        "project":"P", "thread":"T", "organization":"org", "endpoint":"http://localhost:8765",
        "agents":[{"bot_id":"A","model":"モデル","actor":"a","session":"a","source":"human","enabled":true,"tickets":2},
                  {"bot_id":"B","model":"B","actor":"b","session":"b","source":"ai","enabled":false,"tickets":null}]
    }});
    let result = bridge(&path, root, save.clone()).unwrap();
    assert_eq!(result["draft"], save["draft"]);
    assert_eq!(bridge(&path, root, save).unwrap()["error"], "stale");
    assert_eq!(
        bridge(&path, root, json!({"action":"load"})).unwrap(),
        result
    );
}

#[cfg(test)]
#[test]
fn settings_bridge_drives_isolated_worker_ticket_limit() {
    use serde_json::json;

    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let path = root.join("openbot.json");
    let save = json!({"action":"save", "revision":null, "draft":{
        "project":"P", "thread":"T", "organization":"org", "endpoint":"http://localhost:8765",
        "agents":[{"bot_id":"A","model":"modelA","actor":"a","session":"a","source":"human","enabled":true,"tickets":2}]
    }});
    let saved = bridge(&path, root, save).unwrap();
    assert!(saved.get("error").is_none());

    let manifest = Path::new(env!("CARGO_MANIFEST_DIR"));
    let output = Command::new("python")
        .args(["-E", "-s", "-B", "-X", "utf8"])
        .arg(manifest.join("tests/fixtures/openbot_worker_probe.py"))
        .arg(manifest.join("../../../integrations/openbot"))
        .arg(&path)
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
}

fn bridge(path: &Path, root: &Path, mut args: Value) -> Result<Value, Fault> {
    let cli = std::env::current_exe()
        .map_err(|_| host_unavailable())?
        .with_file_name("swarm.exe");
    let mut script = cli.with_file_name("integrations/openbot/settings.py");
    if cfg!(any(debug_assertions, test)) && !script.is_file() {
        script =
            Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../integrations/openbot/settings.py");
    }
    args["root"] = serde_json::json!(root);
    args["cli"] = serde_json::json!(cli);
    let mut command = Command::new("python");
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000);
    }
    let failure = || {
        Fault::new(
            "OPENBOT_RUNTIME",
            8,
            "Check Python 3.10+ and OpenBot installation",
        )
    };
    let mut child = command
        .args(["-E", "-s", "-B", "-X", "utf8"])
        .arg(script)
        .arg("--config")
        .arg(path)
        .arg("gui")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| failure())?;
    let input = child
        .stdin
        .take()
        .ok_or_else(failure)?
        .write_all(args.to_string().as_bytes());
    let output = child.wait_with_output().map_err(|_| failure())?;
    if input.is_err() || !output.status.success() {
        return Err(failure());
    }
    serde_json::from_slice(&output.stdout).map_err(|_| failure())
}

#[tauri::command]
pub async fn gui_openbot(
    window: tauri::WebviewWindow,
    state: State<'_, SharedHost>,
    selection: State<'_, Selection>,
    expected_account_id: String,
    mut args: Value,
) -> Result<Value, Fault> {
    if window.label() != "main" || !matches!(args["action"].as_str(), Some("load" | "save" | "pick" | "default" | "discover")) {
        return Err(host_unavailable());
    }
    let shared = state.inner().clone();
    let account = expected_account_id.clone();
    let root = with_host(shared.clone(), move |host| host.openbot_root(&account)).await?;
    let default = root.join("openbot.json");
    let change = matches!(args["action"].as_str(), Some("pick" | "default"));
    let path = if args["action"] == "pick" {
        let picker = window
            .dialog()
            .file()
            .set_parent(&window)
            .add_filter("OpenBot", &["json"]);
        let Some(file) = tauri::async_runtime::spawn_blocking(move || picker.blocking_pick_file())
            .await
            .map_err(|_| host_unavailable())?
        else {
            return Ok(Value::Null);
        };
        let path = file.into_path().map_err(|_| host_unavailable())?;
        if !path.is_file() {
            return Err(host_unavailable());
        }
        path
    } else if change {
        default
    } else {
        selection
            .0
            .lock()
            .map_err(|_| host_unavailable())?
            .clone()
            .unwrap_or(default)
    };
    if change {
        args["action"] = "load".into();
    }
    let target = path.clone();
    let result = if args["action"] == "discover" {
        // Network waits must not block other GUI operations.
        let answer = tauri::async_runtime::spawn_blocking(move || bridge(&target, &root, args))
            .await
            .map_err(|_| host_unavailable())??;
        with_host(shared, move |host| host.openbot_root(&expected_account_id).map(|_| answer)).await?
    } else {
        with_host(shared, move |host| {
            let root = host.openbot_root(&expected_account_id)?;
            if args["action"] == "save" && args["path"] != serde_json::json!(target) {
                return Ok(serde_json::json!({"error":"stale"}));
            }
            bridge(&target, &root, args)
        })
        .await?
    };
    if change && result.get("error").is_none() {
        *selection.0.lock().map_err(|_| host_unavailable())? = Some(path);
    }
    Ok(result)
}
