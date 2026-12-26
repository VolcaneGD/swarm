use super::*;

pub(crate) fn dispatch(
    db: &Connection,
    req: &Request,
    actor: &str,
    policy: &Policy,
) -> Result<Value, Fault> {
    let op = req.operation.as_str();
    let inbox = op != "digest.get";
    let key = format!("inbox.v1:{actor}");
    let baseline: Option<i64> = db
        .query_row(
            "SELECT CAST(value AS INTEGER) FROM app_metadata WHERE key=?1",
            [&key],
            |r| r.get(0),
        )
        .optional()?;
    let tip: i64 = db.query_row("SELECT COALESCE(MAX(sequence),0) FROM changes", [], |r| {
        r.get(0)
    })?;
    match op {
        "inbox.status" => return Ok(json!({"enabled":baseline.is_some()})),
        "inbox.enable" => {
            db.execute(
                "INSERT OR IGNORE INTO app_metadata(key,value) VALUES(?1,?2)",
                params![key, tip.to_string()],
            )?;
            return Ok(json!({"enabled":true}));
        }
        "inbox.disable" => {
            db.execute("DELETE FROM app_metadata WHERE key=?1", [key])?;
            return Ok(json!({"enabled":false}));
        }
        "inbox.ack" | "inbox.list" if baseline.is_none() => return Err(denied()),
        _ => {}
    }
    let ack = if op == "inbox.ack" {
        Some(crate::service::required_text(&req.args, "id")?)
    } else {
        None
    };
    let state = match req.args.get("scope") {
        None => "unread",
        Some(Value::String(s)) if matches!(s.as_str(), "read" | "unread" | "all") => s,
        _ => return Err(invalid()),
    };
    let mut read = req.clone();
    read.operation = "changes.get".into();
    let filter = parse(&read)?;
    let since = match req.args.get("since") {
        None => None,
        Some(Value::String(s)) if filter.after.is_none() => Some(
            chrono::DateTime::parse_from_rfc3339(s)
                .map_err(|_| invalid())?
                .to_utc()
                .to_rfc3339_opts(chrono::SecondsFormat::Millis, true),
        ),
        _ => return Err(invalid()),
    };
    validate_scope(db, &read, actor, Some(policy), &filter)?;
    let now = crate::cursor_metadata::now_epoch_seconds();
    let epoch = cursor_epoch(db)?;
    let principal = principal_fingerprint(actor, &read)?;
    let scope = format!(
        "{op}:{state}:{:?}:{}",
        if inbox { baseline } else { None },
        scope_fingerprint(&filter)?
    );
    let scope = digest(scope.as_bytes());
    let context = context_fingerprint(&read.context)?;
    let access = access_fingerprint(db, actor, Some(policy), &read)?;
    let mut position = if inbox {
        baseline.unwrap()
    } else if let Some(since) = since {
        db.query_row(
            "SELECT COALESCE(MIN(sequence)-1,?2) FROM changes WHERE created_at>=?1",
            params![since, tip],
            |r| r.get(0),
        )?
    } else {
        tip
    };
    if let Some(after) = &filter.after {
        let cursor = decode(db, after, now)?;
        if cursor.epoch != epoch
            || cursor.principal != principal
            || cursor.scope != scope
            || cursor.context != context
            || cursor.access != access
            || cursor.sequence > tip
        {
            return Err(resync());
        }
        position = cursor.sequence;
    }
    let project: String = db.query_row(
        "SELECT project_id FROM ai_identities WHERE id=?1",
        [actor],
        |r| r.get(0),
    )?;
    let prefix = format!("inbox-read.v1:{actor}:");
    // Only live creation events qualify. Never copy bodies or filenames into cursor/ack state.
    let mut q=db.prepare("SELECT c.sequence,c.operation,c.entity_id,c.created_at,t.name,
        parent.author_id=?2, instr(p.body,?3)>0 OR instr(p.body,?4)>0, a.value IS NOT NULL
        FROM changes c LEFT JOIN posts p ON p.id=c.entity_id AND c.operation!='thread.create'
        JOIN threads t ON t.id=CASE WHEN c.operation='thread.create' THEN c.entity_id ELSE p.thread_id END
        LEFT JOIN posts parent ON parent.thread_id=p.thread_id AND parent.no=p.reply_to AND parent.deleted_at IS NULL
        LEFT JOIN app_metadata a ON a.key=?5||c.entity_id
        WHERE c.sequence>?1 AND c.operation IN ('thread.create','post.create','response.create')
        AND p.deleted_at IS NULL AND (?6 IS NULL OR c.entity_id=?6)
        AND (?7=0 OR (p.author_id!=?2 AND (parent.author_id=?2 OR instr(p.body,?3)>0 OR instr(p.body,?4)>0)))
        ORDER BY c.sequence")?;
    let mut rows = q.query(params![
        position,
        actor,
        format!("@actor({actor})"),
        format!("@project({project})"),
        prefix,
        ack,
        inbox
    ])?;
    let mut items = Vec::new();
    let mut more = false;
    while let Some(row) = rows.next()? {
        let seq: i64 = row.get(0)?;
        let operation: String = row.get(1)?;
        let id: String = row.get(2)?;
        let time: String = row.get(3)?;
        let seen: bool = row.get(7)?;
        if inbox && ack.is_none() && state != "all" && seen != (state == "read") {
            continue;
        }
        let Some(mut item) = event_item(
            db,
            &read,
            actor,
            Some(policy),
            &filter,
            Event {
                operation: &operation,
                entity_id: &id,
                created_at: &time,
            },
        )?
        else {
            continue;
        };
        if ack.is_some() {
            db.execute(
                "INSERT OR IGNORE INTO app_metadata(key,value) VALUES(?1,'1')",
                [format!("{prefix}{id}")],
            )?;
            return Ok(json!({"event_id":id,"read":true}));
        }
        if items.len() >= filter.limit as usize {
            more = true;
            break;
        }
        position = seq;
        item["event_id"] = json!(id);
        item["thread_name"] = json!(row.get::<_, String>(4)?);
        item["reply_to_me"] = json!(row.get::<_, Option<bool>>(5)?.unwrap_or(false));
        item["mentioned"] = json!(row.get::<_, Option<bool>>(6)?.unwrap_or(false));
        if inbox {
            item["read"] = json!(seen)
        }
        items.push(item);
    }
    if ack.is_some() {
        return Err(missing());
    }
    let next = build_cursor(
        if more { position } else { tip },
        &epoch,
        &principal,
        &scope,
        &context,
        &access,
        now,
    );
    Ok(json!({"items":items,"has_more":more,"next_cursor":encode(db,&next)?}))
}
