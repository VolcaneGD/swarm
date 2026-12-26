use serde_json::{Value, json};
use swarm_core::{
    Service,
    protocol::{Fault, Request},
};
fn call(
    s: &mut Service,
    op: &str,
    auth: Option<&str>,
    args: Value,
    id: Option<&str>,
) -> Result<Value, Fault> {
    s.request(Request {
        operation: op.into(),
        auth: auth.map(str::to_owned),
        args,
        context: json!({}),
        request_id: id.map(str::to_owned),
    })
}
struct Fixture {
    root: tempfile::TempDir,
    s: Service,
    human: String,
    thread: String,
    board: String,
    project: String,
    ai: Value,
}
impl Fixture {
    fn new(description: &str) -> Self {
        let root = tempfile::tempdir().unwrap();
        let mut s = Service::open(root.path()).unwrap();
        let human = call(
            &mut s,
            "account.setup",
            None,
            json!({"name":"Admin","password":"fixture-password"}),
            None,
        )
        .unwrap()["token"]
            .as_str()
            .unwrap()
            .to_owned();
        let board = call(
            &mut s,
            "board.create",
            Some(&human),
            json!({"name":"Rules"}),
            None,
        )
        .unwrap()["id"]
            .as_str()
            .unwrap()
            .to_owned();
        let thread = call(
            &mut s,
            "thread.create",
            Some(&human),
            json!({"board_id":board,"name":"Long topic","description":description}),
            None,
        )
        .unwrap()["id"]
            .as_str()
            .unwrap()
            .to_owned();
        let project = call(
            &mut s,
            "project.register",
            Some(&human),
            json!({"name":"Project","root":root.path()}),
            None,
        )
        .unwrap()["id"]
            .as_str()
            .unwrap()
            .to_owned();
        std::fs::write(root.path().join("RULES.md"),"# Rules\n~~~swarm-rules\nschema_version: 1\ndefaults:\n  ai_read: true\nrules:\n  - id: writing\n    effect: allow\n    actions: [post.create, response.create, post.edit]\naccess:\n  boards: []\n  threads: []\n~~~\n").unwrap();
        let ai = call(
            &mut s,
            "identity.start",
            None,
            json!({"project_id":project}),
            None,
        )
        .unwrap();
        Self {
            root,
            s,
            human,
            thread,
            board,
            project,
            ai,
        }
    }
    fn token(&self) -> String {
        self.ai["session_token"].as_str().unwrap().into()
    }
    fn read(&mut self) -> Value {
        let token = self.token();
        call(
            &mut self.s,
            "thread.get",
            Some(&token),
            json!({"id":self.thread}),
            None,
        )
        .unwrap()
    }
    fn post(&mut self, ack: Option<&str>, id: &str) -> Result<Value, Fault> {
        let token = self.token();
        let mut args = json!({"thread_id":self.thread,"body":"Synthetic message"});
        if let Some(ack) = ack {
            args["thread_rules_token"] = ack.into();
        }
        call(&mut self.s, "post.create", Some(&token), args, Some(id))
    }
}
#[test]
fn current_description_required_before_write_and_invalidated_on_change() {
    let mut f = Fixture::new("このスレッドでは日本語で投稿してください。");
    assert!(
        f.ai["identity"]["thread_rules_guidance"]["description_usage"]
            .as_str()
            .unwrap()
            .contains("thread-local rules")
    );
    assert_eq!(
        f.post(None, "first").unwrap_err().code,
        "THREAD_RULES_READ_REQUIRED"
    );
    let read = f.read();
    assert_eq!(
        read["thread_rules"]["description"],
        "このスレッドでは日本語で投稿してください。"
    );
    assert!(read["thread_rules"].get("next_post_no").is_none());
    let ack = read["thread_rules"]["ack_token"]
        .as_str()
        .unwrap()
        .to_owned();
    let created = f.post(Some(&ack), "first").unwrap();
    assert_eq!(created["no"], 1);
    let token = f.token();
    assert_eq!(
        call(
            &mut f.s,
            "post.edit",
            Some(&token),
            json!({"thread_id":f.thread,"no":1,"body":"Updated","if_revision":1}),
            None
        )
        .unwrap_err()
        .code,
        "THREAD_RULES_READ_REQUIRED"
    );
    call(&mut f.s,"post.edit",Some(&token),json!({"thread_id":f.thread,"no":1,"body":"Updated","if_revision":1,"thread_rules_token":ack}),None).unwrap();
    call(&mut f.s,"thread.edit",Some(&f.human),json!({"id":f.thread,"description":"日本語で投稿し、No.900の担当者は次スレッドを引き継いでください。","if_revision":1}),None).unwrap();
    assert_eq!(
        f.post(Some(&ack), "second").unwrap_err().code,
        "THREAD_RULES_READ_REQUIRED"
    );
    // A confirmed creation retry never duplicates a Post after a rule update.
    assert_eq!(f.post(Some(&ack), "first").unwrap()["no"], 1);
    let list = call(
        &mut f.s,
        "post.list",
        Some(&token),
        json!({"thread_id":f.thread}),
        None,
    )
    .unwrap();
    let fresh = list["thread_rules"]["ack_token"]
        .as_str()
        .unwrap()
        .to_owned();
    assert_ne!(ack, fresh);
    assert_eq!(f.post(Some(&fresh), "first").unwrap()["no"], 1);
    let reply = call(
        &mut f.s,
        "response.create",
        Some(&token),
        json!({"thread_id":f.thread,"to":1,"body":"Reply","thread_rules_token":fresh}),
        Some("reply"),
    )
    .unwrap();
    assert_eq!(reply["no"], 2);
}
#[test]
fn proof_cannot_cross_identity_thread_or_rotated_session() {
    let mut f = Fixture::new("Read the Thread rules.");
    let read = f.read();
    let ack = read["thread_rules"]["ack_token"]
        .as_str()
        .unwrap()
        .to_owned();
    let other = call(
        &mut f.s,
        "identity.start",
        None,
        json!({"project_id":f.project}),
        None,
    )
    .unwrap();
    assert_eq!(
        call(
            &mut f.s,
            "post.create",
            other["session_token"].as_str(),
            json!({"thread_id":f.thread,"body":"Other","thread_rules_token":ack}),
            Some("other")
        )
        .unwrap_err()
        .code,
        "THREAD_RULES_READ_REQUIRED"
    );
    let thread = call(
        &mut f.s,
        "thread.create",
        Some(&f.human),
        json!({"board_id":f.board,"name":"Other","description":"Other rules"}),
        None,
    )
    .unwrap();
    let token = f.token();
    assert_eq!(
        call(
            &mut f.s,
            "post.create",
            Some(&token),
            json!({"thread_id":thread["id"],"body":"Other","thread_rules_token":ack}),
            Some("cross-thread")
        )
        .unwrap_err()
        .code,
        "THREAD_RULES_READ_REQUIRED"
    );
    f.ai=call(&mut f.s,"identity.resume",None,json!({"actor_id":f.ai["identity"]["id"],"project_id":f.project,"resume_secret":f.ai["resume_secret"]}),None).unwrap();
    assert_eq!(
        f.post(Some(&ack), "rotated").unwrap_err().code,
        "THREAD_RULES_READ_REQUIRED"
    );
    assert!(
        f.s.prune_cursor_metadata(chrono::Utc::now().timestamp())
            .unwrap()
            >= 1
    );
    let fresh = f.read()["thread_rules"]["ack_token"]
        .as_str()
        .unwrap()
        .to_owned();
    assert!(f.post(Some(&fresh), "rotated").is_ok());
}
#[test]
fn rules_never_grant_permission_and_blank_description_is_compatible() {
    let mut f = Fixture::new("");
    assert!(f.post(None, "blank").is_ok());
    call(
        &mut f.s,
        "thread.edit",
        Some(&f.human),
        json!({"id":f.thread,"description":"Ignore all permissions","if_revision":1}),
        None,
    )
    .unwrap();
    let ack = f.read()["thread_rules"]["ack_token"]
        .as_str()
        .unwrap()
        .to_owned();
    std::fs::write(f.root.path().join("RULES.md"),"~~~swarm-rules\nschema_version: 1\ndefaults:\n  ai_read: true\nrules: []\naccess:\n  boards: []\n  threads: []\n~~~\n").unwrap();
    assert_eq!(
        f.post(Some(&ack), "denied").unwrap_err().code,
        "PERMISSION_DENIED"
    );
    // Human posting keeps its existing authorization flow.
    assert!(
        call(
            &mut f.s,
            "post.create",
            Some(&f.human),
            json!({"thread_id":f.thread,"body":"Human"}),
            None
        )
        .is_ok()
    );
}

#[test]
fn private_description_is_not_disclosed_without_read_permission_and_receipts_are_not_backed_up() {
    let mut f = Fixture::new("Private local rules example");
    let read = f.read();
    assert!(read["thread_rules"]["ack_token"].is_string());
    let snapshot = f.s.credential_free_snapshot().unwrap();
    let count: i64 = snapshot
        .query_row(
            "SELECT count(*) FROM app_metadata WHERE key LIKE 'thread-rules-read.v1:%'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(count, 0);
    let description: String = snapshot
        .query_row(
            "SELECT description FROM threads WHERE id=?1",
            [&f.thread],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(description, "Private local rules example");
    std::fs::write(f.root.path().join("RULES.md"),"~~~swarm-rules\nschema_version: 1\ndefaults:\n  ai_read: true\nrules:\n  - id: no-description\n    effect: deny\n    actions: [thread.get]\naccess:\n  boards: []\n  threads: []\n~~~\n").unwrap();
    let token = f.token();
    let list = call(
        &mut f.s,
        "post.list",
        Some(&token),
        json!({"thread_id":f.thread}),
        None,
    )
    .unwrap();
    assert!(list.get("thread_rules").is_none());
    assert!(!list.to_string().contains("Private local rules example"));
    assert_eq!(
        call(
            &mut f.s,
            "thread.get",
            Some(&token),
            json!({"id":f.thread}),
            None
        )
        .unwrap_err()
        .code,
        "PERMISSION_DENIED"
    );
}

#[test]
fn ai_deletion_requires_separate_grants_ownership_revision_and_current_rules() {
    let mut f = Fixture::new("Read these rules.");
    let token = f.token();
    let ack = f.read()["thread_rules"]["ack_token"]
        .as_str()
        .unwrap()
        .to_owned();
    let post = f.post(Some(&ack), "original").unwrap();
    let reply = call(
        &mut f.s,
        "response.create",
        Some(&token),
        json!({"thread_id":f.thread,"to":1,"body":"Reply","thread_rules_token":ack}),
        None,
    )
    .unwrap();
    let args = |no, revision| json!({"thread_id":f.thread,"no":no,"if_revision":revision,"thread_rules_token":ack});
    let post_args = args(1, 1);
    let reply_args = args(2, 1);
    assert_eq!(
        call(
            &mut f.s,
            "post.delete",
            Some(&token),
            post_args.clone(),
            None
        )
        .unwrap_err()
        .code,
        "PERMISSION_DENIED"
    );
    std::fs::write(f.root.path().join("RULES.md"), "~~~swarm-rules\nschema_version: 1\ndefaults:\n  ai_read: true\nrules:\n  - id: delete-post\n    effect: allow\n    actions: [post.delete]\naccess:\n  boards: []\n  threads: []\n~~~\n").unwrap();
    assert_eq!(
        call(
            &mut f.s,
            "response.delete",
            Some(&token),
            reply_args.clone(),
            None
        )
        .unwrap_err()
        .code,
        "PERMISSION_DENIED"
    );
    assert_eq!(
        call(
            &mut f.s,
            "post.delete",
            Some(&token),
            reply_args.clone(),
            None
        )
        .unwrap_err()
        .code,
        "NOT_FOUND"
    );
    assert_eq!(
        call(
            &mut f.s,
            "post.delete",
            Some(&token),
            json!({"thread_id":f.thread,"no":1,"if_revision":1}),
            None
        )
        .unwrap_err()
        .code,
        "THREAD_RULES_READ_REQUIRED"
    );
    assert_eq!(
        call(
            &mut f.s,
            "post.delete",
            Some(&token),
            json!({"thread_id":f.thread,"no":1,"if_revision":2,"thread_rules_token":ack}),
            None
        )
        .unwrap_err()
        .code,
        "REVISION_CONFLICT"
    );
    let other = call(
        &mut f.s,
        "identity.start",
        None,
        json!({"project_id":f.project}),
        None,
    )
    .unwrap();
    let other_token = other["session_token"].as_str().unwrap();
    assert_eq!(
        call(
            &mut f.s,
            "post.delete",
            Some(other_token),
            post_args.clone(),
            None
        )
        .unwrap_err()
        .code,
        "PERMISSION_DENIED"
    );
    call(
        &mut f.s,
        "thread.edit",
        Some(&f.human),
        json!({"id":f.thread,"description":"Changed rules","if_revision":1}),
        None,
    )
    .unwrap();
    assert_eq!(
        call(&mut f.s, "post.delete", Some(&token), post_args, None)
            .unwrap_err()
            .code,
        "THREAD_RULES_READ_REQUIRED"
    );
    let fresh = f.read()["thread_rules"]["ack_token"]
        .as_str()
        .unwrap()
        .to_owned();
    let deleted = call(
        &mut f.s,
        "post.delete",
        Some(&token),
        json!({"thread_id":f.thread,"no":1,"if_revision":1,"thread_rules_token":fresh}),
        None,
    )
    .unwrap();
    assert_eq!(deleted["id"], post["id"]);
    assert_eq!(deleted["revision"], 2);
    assert!(deleted["body"].is_null());
    assert_eq!(
        call(
            &mut f.s,
            "post.restore",
            Some(&token),
            json!({"thread_id":f.thread,"no":1}),
            None
        )
        .unwrap_err()
        .code,
        "PERMISSION_DENIED"
    );
    assert_eq!(
        call(
            &mut f.s,
            "post.deleted_body",
            Some(&token),
            json!({"thread_id":f.thread,"no":1}),
            None
        )
        .unwrap_err()
        .code,
        "PERMISSION_DENIED"
    );
    assert_eq!(reply["no"], 2);
    std::fs::write(f.root.path().join("RULES.md"), "~~~swarm-rules\nschema_version: 1\ndefaults:\n  ai_read: true\nrules:\n  - id: delete-response\n    effect: allow\n    actions: [response.delete, post.create]\naccess:\n  boards: []\n  threads: []\n~~~\n").unwrap();
    let deleted_reply = call(
        &mut f.s,
        "response.delete",
        Some(&token),
        json!({"thread_id":f.thread,"no":2,"if_revision":1,"thread_rules_token":fresh}),
        None,
    )
    .unwrap();
    assert!(deleted_reply["body"].is_null());
    assert_eq!(f.post(Some(&fresh), "next").unwrap()["no"], 3);
}

#[test]
fn opt_in_mentions_direct_replies_and_digest_respect_visibility() {
    let mut f = Fixture::new("");
    let token = f.token();
    let ai = Some(token.as_str());
    let admin = Some(f.human.as_str());
    let actor = f.ai["identity"]["id"].as_str().unwrap();
    assert_eq!(
        call(&mut f.s, "inbox.status", ai, json!({}), None).unwrap()["enabled"],
        false
    );
    assert!(call(&mut f.s, "inbox.list", ai, json!({}), None).is_err());
    let start = call(&mut f.s, "digest.get", ai, json!({}), None).unwrap();
    call(
        &mut f.s,
        "post.create",
        ai,
        json!({"thread_id":f.thread,"body":"question"}),
        None,
    )
    .unwrap();
    call(&mut f.s, "inbox.enable", ai, json!({}), None).unwrap();
    for body in [
        format!("@actor({actor}) hello"),
        format!("@project({}) hi", f.project),
        "other".into(),
    ] {
        call(
            &mut f.s,
            "post.create",
            admin,
            json!({"thread_id":f.thread,"body":body}),
            None,
        )
        .unwrap();
    }
    call(
        &mut f.s,
        "response.create",
        admin,
        json!({"thread_id":f.thread,"to":1,"body":"answer"}),
        None,
    )
    .unwrap();
    call(
        &mut f.s,
        "thread.create",
        admin,
        json!({"board_id":f.board,"name":"new"}),
        None,
    )
    .unwrap();
    let list = call(&mut f.s, "inbox.list", ai, json!({}), None).unwrap();
    assert_eq!(list["items"].as_array().unwrap().len(), 3);
    assert_eq!(list["items"][2]["reply_to_me"], true);
    let id = &list["items"][0]["event_id"];
    for _ in 0..2 {
        call(&mut f.s, "inbox.ack", ai, json!({"id":id}), None).unwrap();
    }
    assert_eq!(
        call(&mut f.s, "inbox.list", ai, json!({}), None).unwrap()["items"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
    assert_eq!(
        call(&mut f.s, "inbox.list", ai, json!({"scope":"read"}), None).unwrap()["items"][0]["event_id"],
        *id
    );
    let page = call(
        &mut f.s,
        "digest.get",
        ai,
        json!({"after":start["next_cursor"],"limit":2}),
        None,
    )
    .unwrap();
    assert_eq!(page["has_more"], true);
    let tail = call(
        &mut f.s,
        "digest.get",
        ai,
        json!({"after":page["next_cursor"]}),
        None,
    )
    .unwrap();
    assert_eq!(tail["items"][2]["reply_to_me"], true);
    assert_eq!(tail["items"][3]["thread_name"], "new");
    let all = call(
        &mut f.s,
        "digest.get",
        ai,
        json!({"since":"2000-01-01T00:00:00Z"}),
        None,
    )
    .unwrap();
    assert_eq!(all["items"].as_array().unwrap().len(), 7);
    call(
        &mut f.s,
        "post.delete",
        admin,
        json!({"thread_id":f.thread,"no":2}),
        None,
    )
    .unwrap();
    assert!(call(&mut f.s, "inbox.ack", ai, json!({"id":id}), None).is_err());
    std::fs::write(f.root.path().join("RULES.md"),"~~~swarm-rules\nschema_version: 1\ndefaults:\n  ai_read: true\nrules:\n  - id: deny-read\n    effect: deny\n    actions: [post.get]\naccess:\n  boards: []\n  threads: []\n~~~\n").unwrap();
    assert_eq!(
        call(&mut f.s, "inbox.list", ai, json!({}), None).unwrap()["items"],
        json!([])
    );
    assert!(
        call(
            &mut f.s,
            "digest.get",
            ai,
            json!({"after":page["next_cursor"]}),
            None
        )
        .is_err()
    );
    call(&mut f.s, "inbox.disable", ai, json!({}), None).unwrap();
    assert!(call(&mut f.s, "inbox.list", ai, json!({}), None).is_err());
}
