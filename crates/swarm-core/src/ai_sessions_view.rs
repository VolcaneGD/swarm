//! Administrator view of AI identity lifetime and authenticated activity.
use crate::{protocol::Fault, service::timestamp};
use rusqlite::{Connection, params};
use serde_json::{Value, json};

pub(crate) fn record_connection(db: &Connection, actor: &str) -> Result<(), Fault> {
    db.execute(
        "INSERT INTO app_metadata(key,value) VALUES(?1,?2) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        params![format!("ai-last-connection-v1:{actor}"), timestamp()],
    )?;
    Ok(())
}

pub(crate) fn list(db: &Connection, account: &str) -> Result<Value, Fault> {
    let admin: bool = db.query_row(
        "SELECT EXISTS(SELECT 1 FROM accounts WHERE id=?1 AND is_admin=1 AND disabled=0)",
        [account],
        |row| row.get(0),
    )?;
    if !admin {
        return Err(Fault::new(
            "PERMISSION_DENIED",
            4,
            "Administrator access required",
        ));
    }
    let mut statement = db.prepare(
        "SELECT i.id,i.project_id,p.name,i.model_name,i.display_id,i.expires_at,
         EXISTS(SELECT 1 FROM ai_sessions s WHERE s.actor_id=i.id),
         (SELECT value FROM app_metadata WHERE key='ai-last-connection-v1:' || i.id),
         COALESCE((SELECT value FROM app_metadata WHERE key='declared-model-v1:' || i.id),
             CASE WHEN i.model_source='declared' THEN i.model_name END)
         FROM ai_identities i JOIN projects p ON p.id=i.project_id ORDER BY i.created_at,i.id",
    )?;
    let items = statement.query_map([], |row| Ok(json!({
        "id":row.get::<_,String>(0)?, "project_id":row.get::<_,String>(1)?,
        "project_name":row.get::<_,String>(2)?, "model_name":row.get::<_,String>(3)?,
        "display_id":row.get::<_,String>(4)?, "expires_at":row.get::<_,String>(5)?,
        "session_present":row.get::<_,bool>(6)?, "last_connected_at":row.get::<_,Option<String>>(7)?,
        "declared_model_name":row.get::<_,Option<String>>(8)?
    })))?.collect::<Result<Vec<_>, _>>()?;
    Ok(json!({"items":items,"server_time":timestamp()}))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn database() -> Connection {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch("CREATE TABLE accounts(id TEXT,is_admin INTEGER,disabled INTEGER);
          CREATE TABLE projects(id TEXT,name TEXT);
          CREATE TABLE ai_identities(id TEXT,project_id TEXT,model_name TEXT,display_id TEXT,expires_at TEXT,created_at TEXT,model_source TEXT);
          CREATE TABLE ai_sessions(actor_id TEXT);
          CREATE TABLE app_metadata(key TEXT PRIMARY KEY,value TEXT);
          INSERT INTO accounts VALUES('admin',1,0),('user',0,0),('disabled',1,1);
          INSERT INTO projects VALUES('p','Project');
          INSERT INTO ai_identities VALUES('ai','p','Model','display','2020-01-01T00:00:00.000Z','2020-01-01T00:00:00.000Z','automatic');
          INSERT INTO ai_sessions VALUES('ai');").unwrap();
        db
    }

    #[test]
    fn only_enabled_admin_can_view_and_missing_activity_is_unknown() {
        let db = database();
        for account in ["user", "disabled", "missing"] {
            assert_eq!(list(&db, account).unwrap_err().code, "PERMISSION_DENIED");
        }
        let view = list(&db, "admin").unwrap();
        assert_eq!(view["items"][0]["last_connected_at"], Value::Null);
        assert_eq!(view["items"][0]["session_present"], true);
    }

    #[test]
    fn authenticated_activity_is_persisted_per_identity() {
        let db = database();
        record_connection(&db, "ai").unwrap();
        let view = list(&db, "admin").unwrap();
        assert!(view["items"][0]["last_connected_at"].as_str().is_some());
        assert_eq!(
            db.query_row("SELECT count(*) FROM app_metadata", [], |r| r
                .get::<_, i64>(0))
                .unwrap(),
            1
        );
    }
}
