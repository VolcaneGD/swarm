//! Private credential persistence for the future CLI and GUI bridges.
//! No credential returned by this crate belongs in public RPC, stdout, or logs.
use serde::{Deserialize, Serialize};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs::File,
    path::Path,
};
use swarm_core::{
    CredentialCandidate, Service,
    protocol::{Fault, Request},
};
use swarm_platform::CredentialStore;

pub mod human;

const JOURNAL_KEY: &str = "candidate-journal";
const MAX_SLOT_BYTES: usize = 64 * 1024;
const LIMIT_KEY: &str = "storage-limits-v1";
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Limits {
    credential_mib: Option<u64>,
    report_count: Option<u64>,
    revision: u64,
}
impl Default for Limits {
    fn default() -> Self {
        Self {
            credential_mib: Some(256),
            report_count: Some(200),
            revision: 1,
        }
    }
}
impl Limits {
    fn validate(&self) -> Result<(), Fault> {
        if self.revision == 0
            || [self.credential_mib, self.report_count]
                .into_iter()
                .flatten()
                .any(|v| v == 0 || v > 9_007_199_254_740_991)
        {
            return Err(Fault::new("INVALID_INPUT", 2, "Invalid storage settings"));
        }
        Ok(())
    }
}

// The legacy key becomes a small version marker only after every shard is durable.
// Numeric keys are distinct DPAPI entropy domains. No account names in paths.
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Directory {
    version: u32,
    count: usize,
}

fn slot_key(index: usize) -> String {
    format!("candidate-v2-{index}")
}

struct JournalBuffer(Vec<u8>);
impl std::io::Write for JournalBuffer {
    fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
        if bytes.len() > MAX_SLOT_BYTES.saturating_sub(self.0.len()) {
            return Err(std::io::Error::other("Private journal limit exceeded"));
        }
        self.0.extend_from_slice(bytes);
        Ok(bytes.len())
    }
    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

#[derive(Serialize, Deserialize, Default)]
#[serde(deny_unknown_fields)]
struct Journal {
    version: u32,
    slots: BTreeMap<String, Vec<CredentialCandidate>>,
}

pub struct CredentialBroker {
    store: CredentialStore,
    _lease: File,
    // Only keep the index in memory, never a permanent cache of decrypted secrets.
    index: BTreeMap<String, usize>,
    free: BTreeSet<usize>,
    count: usize,
    limits: Limits,
    settings: CredentialStore,
}
impl std::fmt::Debug for CredentialBroker {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("CredentialBroker { [redacted] }")
    }
}
fn storage_error() -> Fault {
    Fault::new("CREDENTIAL_STORAGE", 8, "Private credential storage failed")
}
fn invalid() -> Fault {
    Fault::new(
        "INVALID_CREDENTIAL_JOURNAL",
        8,
        "Private credential journal is invalid",
    )
}
fn valid_slot(slot: &str) -> bool {
    (1..=128).contains(&slot.len())
        && slot
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
}
fn same_subject(a: &CredentialCandidate, b: &CredentialCandidate) -> bool {
    match (a, b) {
        (CredentialCandidate::Human { id: a, .. }, CredentialCandidate::Human { id: b, .. }) => {
            a == b
        }
        (
            CredentialCandidate::Ai {
                id: a,
                project_id: ap,
                ..
            },
            CredentialCandidate::Ai {
                id: b,
                project_id: bp,
                ..
            },
        ) => a == b && ap == bp,
        _ => false,
    }
}
impl CredentialBroker {
    /// One broker owns the shared vault at a time, including all of its slots.
    /// A competing open fails until this broker is dropped or its process exits.
    pub fn open(root: &Path) -> Result<Self, Fault> {
        let store = CredentialStore::open(root).map_err(|_| storage_error())?;
        let lease = acquire_lease(&store)?;
        let settings =
            CredentialStore::open(&root.join("settings")).map_err(|_| storage_error())?;
        let limits: Limits = match settings.get(LIMIT_KEY).map_err(|_| storage_error())? {
            Some(bytes) => serde_json::from_slice(&bytes).map_err(|_| invalid())?,
            None => Limits::default(),
        };
        limits.validate()?;
        let mut broker = Self {
            limits,
            settings,
            store,
            _lease: lease,
            index: BTreeMap::new(),
            free: BTreeSet::new(),
            count: 0,
        };
        broker.observe_restore()?;
        broker.initialize()?;
        Ok(broker)
    }

    fn used(&self) -> u64 {
        self.index
            .keys()
            .filter(|s| !s.starts_with("human-"))
            .count() as u64
    }

    fn full(&self, slot: &str) -> bool {
        !slot.starts_with("human-")
            && !self.index.contains_key(slot)
            && self
                .limits
                .credential_mib
                .is_some_and(|m| self.used() >= m * 16)
    }

    // Called by the authenticated GUI runtime after retention.manage authorization.
    pub fn storage_settings(
        &mut self,
        change: Option<serde_json::Value>,
    ) -> Result<serde_json::Value, Fault> {
        self.observe_restore()?;
        if let Some(value) = change {
            if value.get("credential_mib").is_none() || value.get("report_count").is_none() {
                return Err(Fault::new("INVALID_INPUT", 2, "Missing storage limits"));
            }
            let mut next: Limits = serde_json::from_value(value)
                .map_err(|_| Fault::new("INVALID_INPUT", 2, "Invalid storage settings"))?;
            next.validate()?;
            if next.revision != self.limits.revision {
                return Err(Fault::new("CONFLICT", 6, "Refresh storage settings"));
            }
            if next.credential_mib.is_some_and(|m| m * 16 < self.used()) {
                return Err(Fault::new(
                    "CAPACITY_BELOW_USAGE",
                    6,
                    "Existing AI credentials exceed the selected capacity",
                ));
            }
            next.revision += 1;
            self.settings
                .put(
                    LIMIT_KEY,
                    &serde_json::to_vec(&next).map_err(|_| invalid())?,
                )
                .map_err(|_| storage_error())?;
            self.limits = next;
        }
        let mut result = serde_json::to_value(&self.limits).map_err(|_| invalid())?;
        result["used_slots"] = self.used().into();
        Ok(result)
    }

    // Restore owns the service gate but the broker lease outlives the restored DB.
    // Only an explicit, encrypted reset may invalidate the live index.
    fn observe_restore(&mut self) -> Result<(), Fault> {
        if let Some(marker) = self
            .store
            .get("restore-reset")
            .map_err(|_| storage_error())?
        {
            if marker.as_slice() != b"cleared"
                || self
                    .store
                    .get(JOURNAL_KEY)
                    .map_err(|_| storage_error())?
                    .is_some()
                || self
                    .store
                    .get(&slot_key(0))
                    .map_err(|_| storage_error())?
                    .is_some()
            {
                return Err(invalid());
            }
            self.store
                .remove("restore-reset")
                .map_err(|_| storage_error())?;
            self.index.clear();
            self.free.clear();
            self.count = 0;
        }
        Ok(())
    }

    fn initialize(&mut self) -> Result<(), Fault> {
        let Some(bytes) = self.store.get(JOURNAL_KEY).map_err(|_| storage_error())? else {
            // A lost directory must not silently turn an existing vault into an empty one.
            if self
                .store
                .get(&slot_key(0))
                .map_err(|_| storage_error())?
                .is_some()
            {
                return Err(invalid());
            }
            return Ok(());
        };
        if let Ok(directory) = serde_json::from_slice::<Directory>(&bytes) {
            if directory.version != 2 {
                return Err(invalid());
            }
            self.count = directory.count;
            for i in 0..self.count {
                match self.read_slot(i)? {
                    Some((name, _)) => {
                        if self.index.insert(name, i).is_some() {
                            return Err(invalid());
                        }
                    }
                    None => {
                        self.free.insert(i);
                    }
                }
            }
            return Ok(());
        }

        let old = Self::decode(&bytes)?;
        // Under the exclusive broker lease, v1 remains authoritative until the last
        // atomic replacement. Retrying overwrites only uncommitted migration output.
        for (i, (name, values)) in old.slots.into_iter().enumerate() {
            self.write_slot(i, Some((&name, &values)))?;
            let (saved, check) = self.read_slot(i)?.ok_or_else(invalid)?;
            if saved != name || check != values {
                return Err(invalid());
            }
            self.index.insert(name, i);
        }
        self.publish_count(self.index.len())
    }

    fn publish_count(&mut self, count: usize) -> Result<(), Fault> {
        let data = serde_json::to_vec(&Directory { version: 2, count }).map_err(|_| invalid())?;
        self.store
            .put(JOURNAL_KEY, &data)
            .map_err(|_| storage_error())?;
        self.count = count;
        Ok(())
    }

    fn decode(bytes: &[u8]) -> Result<Journal, Fault> {
        let journal: Journal = serde_json::from_slice(bytes).map_err(|_| invalid())?;
        if journal.version != 1
            || journal.slots.iter().any(|(name, values)| {
                !valid_slot(name)
                    || values.is_empty()
                    || values.len() > 2
                    || values.windows(2).any(|p| !same_subject(&p[0], &p[1]))
            })
        {
            return Err(invalid());
        }
        Ok(journal)
    }

    fn read_slot(&self, i: usize) -> Result<Option<(String, Vec<CredentialCandidate>)>, Fault> {
        let data = self
            .store
            .get(&slot_key(i))
            .map_err(|_| storage_error())?
            .ok_or_else(invalid)?;
        let mut journal = Self::decode(&data)?;
        if journal.slots.len() > 1 {
            return Err(invalid());
        }
        Ok(journal.slots.pop_first())
    }

    fn write_slot(
        &self,
        i: usize,
        entry: Option<(&str, &[CredentialCandidate])>,
    ) -> Result<(), Fault> {
        let mut bytes = JournalBuffer(Vec::new());
        // Same envelope as v1, so even a single near-limit legacy slot still fits.
        let slots: BTreeMap<_, _> = entry.into_iter().collect();
        #[derive(Serialize)]
        struct Record<'a> {
            version: u32,
            slots: BTreeMap<&'a str, &'a [CredentialCandidate]>,
        }
        serde_json::to_writer(&mut bytes, &Record { version: 1, slots })
            .map_err(|_| storage_error())?;
        self.store
            .put(&slot_key(i), &bytes.0)
            .map_err(|_| storage_error())
    }

    fn candidates(&self, slot: &str) -> Result<Vec<CredentialCandidate>, Fault> {
        let Some(&i) = self.index.get(slot) else {
            return Ok(Vec::new());
        };
        let (name, values) = self.read_slot(i)?.ok_or_else(invalid)?;
        if name != slot {
            return Err(invalid());
        }
        Ok(values)
    }

    fn persist(&mut self, slot: &str, values: &[CredentialCandidate]) -> Result<(), Fault> {
        if let Some(&i) = self.index.get(slot) {
            if values.is_empty() {
                // An authenticated empty record distinguishes a vacant slot from file loss.
                self.write_slot(i, None)?;
                self.index.remove(slot);
                self.free.insert(i);
            } else {
                self.write_slot(i, Some((slot, values)))?;
            }
            return Ok(());
        }
        if values.is_empty() {
            return Ok(());
        }
        let i = self.free.first().copied().unwrap_or(self.count);
        if self.full(slot) {
            return Err(Fault::new(
                "CREDENTIAL_CAPACITY",
                8,
                "AI storage full. Increase capacity or select Unlimited in Settings > Data storage.",
            ));
        }
        if self.count == 0 {
            self.publish_count(0)?;
        }
        self.write_slot(i, Some((slot, values)))?;
        if i == self.count {
            // The runtime commits the grant only after the directory update succeeds.
            self.publish_count(i + 1)?;
        }
        self.free.remove(&i);
        self.index.insert(slot.to_owned(), i);
        Ok(())
    }

    /// Persist an uncommitted candidate without discarding the previous one.
    /// The transaction owner must hold the broker lease until commit or rollback.
    pub fn stage_candidate(
        &mut self,
        slot: &str,
        mut candidate: CredentialCandidate,
    ) -> Result<(), Fault> {
        if !valid_slot(slot) {
            return Err(invalid());
        }
        self.observe_restore()?;
        let mut values = self.candidates(slot)?;
        if let Some(previous) = values.last() {
            if !same_subject(previous, &candidate) {
                return Err(invalid());
            }
            if let (
                CredentialCandidate::Human {
                    recovery_code: old, ..
                },
                CredentialCandidate::Human {
                    recovery_code: next,
                    ..
                },
            ) = (previous, &mut candidate)
                && next.is_none()
            {
                *next = old.clone();
            }
        }
        if values.last() == Some(&candidate) {
            return Ok(());
        }
        if values.len() >= 2 {
            return Err(invalid());
        }
        values.push(candidate);
        self.persist(slot, &values)
    }

    fn prepare_issue(&mut self, service: &mut Service, slot: &str) -> Result<(), Fault> {
        self.observe_restore()?;
        if self.full(slot) {
            // A long-running runtime can reach capacity after other sessions expired.
            // Reclaim only candidates rejected by the existing database validity checks.
            self.recover(service)?;
            if self.full(slot) {
                return Err(Fault::new(
                    "CREDENTIAL_CAPACITY",
                    8,
                    "AI storage full. Increase capacity or select Unlimited in Settings > Data storage.",
                ));
            }
            Ok(())
        } else {
            self.recover_slot(service, slot)
        }
    }

    pub fn issue(
        &mut self,
        service: &mut Service,
        slot: &str,
        request: Request,
    ) -> Result<serde_json::Value, Fault> {
        if !valid_slot(slot) {
            return Err(invalid());
        }
        self.prepare_issue(service, slot)?;
        let operation = request.operation.clone();
        service.request_with_credential_sink(request, |grant| {
            let candidate = CredentialCandidate::from_grant(&operation, grant)?;
            self.stage_candidate(slot, candidate)
        })
    }

    /// Save an adapter memo with the grant before its atomic receipt commits.
    pub fn issue_with_receipt(
        &mut self,
        service: &mut Service,
        slot: &str,
        request: Request,
        receipt: &str,
        mut save_memo: impl FnMut(&CredentialCandidate) -> Result<(), Fault>,
    ) -> Result<serde_json::Value, Fault> {
        if !valid_slot(slot) {
            return Err(invalid());
        }
        self.prepare_issue(service, slot)?;
        let operation = request.operation.clone();
        service.request_with_credential_receipt(request, receipt, |grant| {
            let candidate = CredentialCandidate::from_grant(&operation, grant)?;
            self.stage_candidate(slot, candidate.clone())?;
            save_memo(&candidate)
        })
    }

    /// Reconcile encrypted candidates against a committed, read-only DB view.
    /// Does not resume sessions, renew identities, or grant application rights.
    pub fn recover(&mut self, service: &mut Service) -> Result<(), Fault> {
        self.observe_restore()?;
        for slot in self.index.keys().cloned().collect::<Vec<_>>() {
            self.recover_slot(service, &slot)?;
        }
        Ok(())
    }

    fn recover_slot(&mut self, service: &mut Service, slot: &str) -> Result<(), Fault> {
        let candidates = self.candidates(slot)?;
        let mut selected = None;
        let mut selected_rank = 0;
        for candidate in &candidates {
            let validity = service.validate_credential_candidate(candidate)?;
            let rank = if validity.session {
                3
            } else if validity.resume {
                2
            } else if validity.recovery {
                1
            } else {
                0
            };
            if rank > 0 && rank >= selected_rank {
                selected = Some(candidate.clone());
                selected_rank = rank;
            }
        }
        let retained: Vec<_> = selected.into_iter().collect();
        if retained != candidates {
            self.persist(slot, &retained)?;
        }
        Ok(())
    }

    /// Private adapter access only. Never serialize this result as a public reply.
    pub fn credential(
        &mut self,
        service: &mut Service,
        slot: &str,
    ) -> Result<Option<CredentialCandidate>, Fault> {
        if !valid_slot(slot) {
            return Err(invalid());
        }
        self.observe_restore()?;
        self.recover_slot(service, slot)?;
        Ok(self.candidates(slot)?.pop())
    }
}

#[cfg(windows)]
fn acquire_lease(store: &CredentialStore) -> Result<File, Fault> {
    // No secrets are stored in this coordination file. Share mode zero prevents
    // concurrent brokers from losing another slot's journal update.
    store
        .private_lease(".broker.lock")
        .map_err(|_| storage_error())
}
#[cfg(not(windows))]
fn acquire_lease(_store: &CredentialStore) -> Result<File, Fault> {
    Err(storage_error())
}
