//! OmniPhys 0.66 native fail-closed authorization contract.
//! This is a host-side safety gate. It does not publish Zenoh commands or
//! actuate hardware; a production adapter must preserve this boundary.
use hmac::{Hmac, Mac};
use rusqlite::{Connection, TransactionBehavior};
use sha2::{Digest, Sha256};
use std::collections::BTreeSet;
use std::path::Path;
use std::sync::Mutex;
use std::time::Duration;

type HmacSha256 = Hmac<Sha256>;
const MAX_TTL_SECS: u64 = 30;
const MAX_CLOCK_SKEW_SECS: u64 = 2;

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum DenyReason {
    InvalidInput,
    DeviceUnauthenticated,
    TenantMismatch,
    PermissionMissing,
    InvalidCapability,
    ExpiredCapability,
    Replay,
    EmergencyStop,
    WatchdogExpired,
    InterlockOpen,
    DeviceFault,
    Offline,
    ReplayStoreUnavailable,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Decision {
    Deny(DenyReason),
    AllowSimulation { command_digest: String },
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DeviceIdentity {
    pub device_id: String,
    pub tenant_id: String,
    /// Lowercase SHA-256 digest of the registered device credential.
    pub credential_digest: String,
    /// An upstream authentication assertion; it is never trusted without proof verification.
    pub authenticated: bool,
    /// HMAC-SHA256 proof over the versioned tenant/device/credential tuple.
    pub identity_proof: Vec<u8>,
}

impl DeviceIdentity {
    /// Canonical bytes the trusted identity authority must sign with the
    /// separate identity-verification key. This method exposes no key material.
    pub fn proof_payload(&self) -> Vec<u8> {
        format!(
            "ocaf-omni-phys-device-identity-v1\n{}\n{}\n{}",
            self.tenant_id, self.device_id, self.credential_digest
        ).into_bytes()
    }

    fn verify(&self, key: &[u8]) -> bool {
        if !valid_id(&self.device_id) || !valid_id(&self.tenant_id)
            || !valid_sha256_digest(&self.credential_digest) {
            return false;
        }
        let Ok(mut mac) = HmacSha256::new_from_slice(key) else { return false; };
        mac.update(&self.proof_payload());
        mac.verify_slice(&self.identity_proof).is_ok()
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PhysicalCapability {
    pub tenant_id: String,
    pub actor_id: String,
    pub device_id: String,
    pub actions: BTreeSet<String>,
    pub issued_at: u64,
    pub expires_at: u64,
    pub nonce: String,
    pub signature: Vec<u8>,
}

impl PhysicalCapability {
    fn canonical(&self) -> Vec<u8> {
        let actions = self.actions.iter().cloned().collect::<Vec<_>>().join(",");
        format!(
            "ocaf-omni-phys-v1\n{}\n{}\n{}\n{}\n{}\n{}\n{}",
            self.tenant_id, self.actor_id, self.device_id, actions,
            self.issued_at, self.expires_at, self.nonce
        ).into_bytes()
    }

    fn sign(&mut self, key: &[u8]) -> Result<(), DenyReason> {
        let mut mac = HmacSha256::new_from_slice(key).map_err(|_| DenyReason::InvalidCapability)?;
        mac.update(&self.canonical());
        self.signature = mac.finalize().into_bytes().to_vec();
        Ok(())
    }

    fn verify(&self, key: &[u8]) -> bool {
        let Ok(mut mac) = HmacSha256::new_from_slice(key) else { return false; };
        mac.update(&self.canonical());
        mac.verify_slice(&self.signature).is_ok()
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SafetySnapshot {
    pub emergency_stop_latched: bool,
    pub watchdog_heartbeat_at: u64,
    pub watchdog_timeout_secs: u64,
    pub interlocks_closed: Vec<bool>,
    pub online: bool,
    pub device_fault: bool,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PhysicalCommand {
    pub command_id: String,
    pub tenant_id: String,
    pub actor_id: String,
    pub device_id: String,
    pub action: String,
    pub issued_at: u64,
    pub capability: PhysicalCapability,
}

pub struct OmniPhysGate {
    /// Server-only key used to issue and verify physical-action capabilities.
    signing_key: Vec<u8>,
    /// Separate verifier key for proofs issued by the trusted device-identity authority.
    identity_verification_key: Vec<u8>,
    replay_db: Mutex<Connection>,
}

impl OmniPhysGate {
    /// Creates an isolated in-memory replay ledger for deterministic tests.
    /// Capability signing and identity-proof verification require separate keys.
    pub fn new(
        signing_key: Vec<u8>,
        identity_verification_key: Vec<u8>,
    ) -> Result<Self, DenyReason> {
        let connection = Connection::open_in_memory()
            .map_err(|_| DenyReason::ReplayStoreUnavailable)?;
        Self::from_connection(signing_key, identity_verification_key, connection)
    }

    /// Opens a durable SQLite replay ledger. Separate gate instances/processes
    /// using the same database serialize admissions through BEGIN IMMEDIATE.
    /// The capability key and the identity-authority verification key are distinct.
    pub fn with_replay_db(
        signing_key: Vec<u8>,
        identity_verification_key: Vec<u8>,
        path: impl AsRef<Path>,
    ) -> Result<Self, DenyReason> {
        let path = path.as_ref();
        if path.as_os_str().is_empty() || path == Path::new(":memory:") {
            return Err(DenyReason::InvalidInput);
        }
        let connection = Connection::open(path)
            .map_err(|_| DenyReason::ReplayStoreUnavailable)?;
        Self::from_connection(signing_key, identity_verification_key, connection)
    }

    fn from_connection(
        signing_key: Vec<u8>,
        identity_verification_key: Vec<u8>,
        connection: Connection,
    ) -> Result<Self, DenyReason> {
        if signing_key.len() < 32
            || identity_verification_key.len() < 32
            || signing_key == identity_verification_key {
            return Err(DenyReason::InvalidCapability);
        }
        connection.busy_timeout(Duration::from_secs(5))
            .map_err(|_| DenyReason::ReplayStoreUnavailable)?;
        connection.execute_batch(
            "PRAGMA journal_mode=WAL;
             PRAGMA synchronous=FULL;
             PRAGMA foreign_keys=ON;
             CREATE TABLE IF NOT EXISTS omni_phys_replay (
                 replay_key TEXT PRIMARY KEY NOT NULL,
                 first_seen_at INTEGER NOT NULL CHECK(first_seen_at > 0)
             ) WITHOUT ROWID;
             CREATE TRIGGER IF NOT EXISTS omni_phys_replay_capacity
             BEFORE INSERT ON omni_phys_replay
             WHEN (SELECT COUNT(*) FROM omni_phys_replay) >= 1000000
             BEGIN
                 SELECT RAISE(ABORT, 'OmniPhys replay ledger capacity reached');
             END;"
        ).map_err(|_| DenyReason::ReplayStoreUnavailable)?;
        Ok(Self {
            signing_key,
            identity_verification_key,
            replay_db: Mutex::new(connection),
        })
    }

    pub fn issue_capability(
        &self,
        tenant_id: String,
        actor_id: String,
        device_id: String,
        actions: BTreeSet<String>,
        issued_at: u64,
        expires_at: u64,
        nonce: String,
    ) -> Result<PhysicalCapability, DenyReason> {
        if !valid_id(&tenant_id) || !valid_id(&actor_id) || !valid_id(&device_id)
            || !valid_id(&nonce) || actions.is_empty() || actions.len() > 16
            || !actions.iter().all(|a| valid_id(a))
            || issued_at == 0 || expires_at <= issued_at
            || issued_at > i64::MAX as u64 || expires_at > i64::MAX as u64
            || expires_at - issued_at > MAX_TTL_SECS {
            return Err(DenyReason::InvalidInput);
        }
        let mut capability = PhysicalCapability {
            tenant_id, actor_id, device_id, actions, issued_at, expires_at,
            nonce, signature: Vec::new(),
        };
        capability.sign(&self.signing_key)?;
        Ok(capability)
    }

    pub fn evaluate(
        &self,
        command: &PhysicalCommand,
        identity: &DeviceIdentity,
        safety: &SafetySnapshot,
        now: u64,
    ) -> Decision {
        let deny = Decision::Deny;
        if now == 0 || now > i64::MAX as u64 || !valid_id(&command.command_id) || !valid_id(&command.tenant_id)
            || !valid_id(&command.actor_id) || !valid_id(&command.device_id)
            || !valid_id(&command.action) || command.issued_at == 0 {
            return deny(DenyReason::InvalidInput);
        }
        if !valid_id(&identity.device_id) || !valid_id(&identity.tenant_id)
            || identity.device_id != command.device_id
            || identity.tenant_id != command.tenant_id {
            return deny(DenyReason::TenantMismatch);
        }
        if !identity.authenticated || !identity.verify(&self.identity_verification_key) {
            return deny(DenyReason::DeviceUnauthenticated);
        }
        let cap = &command.capability;
        if cap.tenant_id != command.tenant_id || cap.actor_id != command.actor_id
            || cap.device_id != command.device_id || !cap.actions.contains(&command.action) {
            return deny(DenyReason::PermissionMissing);
        }
        if !cap.verify(&self.signing_key) || !valid_id(&cap.nonce)
            || cap.actions.is_empty() || cap.actions.len() > 16
            || !cap.actions.iter().all(|a| valid_id(a)) {
            return deny(DenyReason::InvalidCapability);
        }
        if cap.issued_at == 0 || cap.issued_at > i64::MAX as u64
            || cap.expires_at > i64::MAX as u64 || cap.expires_at <= now
            || cap.expires_at <= cap.issued_at
            || cap.expires_at - cap.issued_at > MAX_TTL_SECS
            || cap.issued_at > now.saturating_add(MAX_CLOCK_SKEW_SECS)
            || command.issued_at > now.saturating_add(MAX_CLOCK_SKEW_SECS)
            || now.saturating_sub(command.issued_at) > MAX_TTL_SECS {
            return deny(DenyReason::ExpiredCapability);
        }
        if safety.emergency_stop_latched {
            return deny(DenyReason::EmergencyStop);
        }
        if safety.watchdog_timeout_secs == 0
            || safety.watchdog_heartbeat_at > now.saturating_add(MAX_CLOCK_SKEW_SECS)
            || now.saturating_sub(safety.watchdog_heartbeat_at) > safety.watchdog_timeout_secs {
            return deny(DenyReason::WatchdogExpired);
        }
        if safety.interlocks_closed.is_empty() || safety.interlocks_closed.iter().any(|v| !v) {
            return deny(DenyReason::InterlockOpen);
        }
        if safety.device_fault { return deny(DenyReason::DeviceFault); }
        if !safety.online { return deny(DenyReason::Offline); }

        let mut connection = match self.replay_db.lock() {
            Ok(guard) => guard,
            Err(_) => return deny(DenyReason::ReplayStoreUnavailable),
        };
        let nonce_scope = format!(
            "omni-phys-replay-v1\nnonce\n{}\n{}\n{}",
            command.tenant_id, command.device_id, cap.nonce
        );
        let command_scope = format!(
            "omni-phys-replay-v1\ncommand\n{}\n{}\n{}",
            command.tenant_id, command.device_id, command.command_id
        );
        let nonce_key = format!("nonce:{:x}", Sha256::digest(nonce_scope.as_bytes()));
        let command_key = format!("command:{:x}", Sha256::digest(command_scope.as_bytes()));
        // Read old unscoped keys during migration so an entry admitted by a
        // previous runtime cannot be replayed after the namespace upgrade.
        let legacy_nonce_key = format!("nonce:{}", cap.nonce);
        let legacy_command_key = format!("command:{}", command.command_id);
        let replay_admission = (|| -> Result<bool, rusqlite::Error> {
            let tx = connection.transaction_with_behavior(TransactionBehavior::Immediate)?;
            for replay_key in [
                &nonce_key,
                &command_key,
                &legacy_nonce_key,
                &legacy_command_key,
            ] {
                let exists: bool = tx.query_row(
                    "SELECT EXISTS(SELECT 1 FROM omni_phys_replay WHERE replay_key=?1)",
                    [replay_key],
                    |row| row.get(0),
                )?;
                if exists {
                    return Ok(false);
                }
            }
            tx.execute(
                "INSERT INTO omni_phys_replay(replay_key,first_seen_at) VALUES(?1,?2)",
                (&nonce_key, now as i64),
            )?;
            tx.execute(
                "INSERT INTO omni_phys_replay(replay_key,first_seen_at) VALUES(?1,?2)",
                (&command_key, now as i64),
            )?;
            tx.commit()?;
            Ok(true)
        })();
        match replay_admission {
            Ok(true) => {}
            Ok(false) => return deny(DenyReason::Replay),
            Err(_) => return deny(DenyReason::ReplayStoreUnavailable),
        }
        let canonical = format!("{}\n{}\n{}\n{}\n{}",
            command.tenant_id, command.actor_id, command.device_id,
            command.action, command.command_id);
        let digest = format!("{:x}", Sha256::digest(canonical.as_bytes()));
        Decision::AllowSimulation { command_digest: digest }
    }
}

fn valid_id(value: &str) -> bool {
    !value.is_empty() && value.len() <= 128 && value.is_ascii()
        && !value.starts_with('.') && !value.ends_with('.') && !value.contains("..")
        && value.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-' | b'.' | b':'))
}

fn valid_sha256_digest(value: &str) -> bool {
    value.len() == 64 && value.bytes().all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}

/// Fixed Zenoh-facing simulation key expression. This topic must never be
/// bridged to a physical actuator by a production transport deployment.
pub const OMNI_PHYS_SIMULATION_TOPIC: &str = "ocaf/simulation/omni-phys/command";

/// Admission seam implemented by the native fail-closed OmniPhys gate.
pub trait OmniPhysAdmission: Send + Sync {
    fn decide(
        &self,
        command: &PhysicalCommand,
        identity: &DeviceIdentity,
        safety: &SafetySnapshot,
        now: u64,
    ) -> Decision;
}

impl OmniPhysAdmission for OmniPhysGate {
    fn decide(
        &self,
        command: &PhysicalCommand,
        identity: &DeviceIdentity,
        safety: &SafetySnapshot,
        now: u64,
    ) -> Decision {
        self.evaluate(command, identity, safety, now)
    }
}

/// A publisher contract that exposes only simulation publication, not
/// arbitrary topic publication or physical actuation.
pub trait OmniPhysSimulationPublisher: Send + Sync {
    type Error;

    fn publish_simulation(
        &self,
        topic: &'static str,
        payload: &[u8],
    ) -> Result<(), Self::Error>;
}

#[derive(Debug, PartialEq, Eq)]
pub enum OmniPhysEnvelopeError {
    InvalidAdmissionDecision,
}

/// Returns the exact simulation envelope. DENY decisions produce no payload.
pub fn omni_phys_simulation_envelope(
    decision: &Decision,
) -> Result<Option<Vec<u8>>, OmniPhysEnvelopeError> {
    match decision {
        Decision::Deny(_) => Ok(None),
        Decision::AllowSimulation { command_digest } => {
            if command_digest.len() != 64
                || !command_digest
                    .bytes()
                    .all(|byte| byte.is_ascii_hexdigit() && !byte.is_ascii_uppercase())
            {
                return Err(OmniPhysEnvelopeError::InvalidAdmissionDecision);
            }
            let payload = format!(
                "OCAF_SIM_V1\nmode=SIMULATION_ONLY\ncommand_digest={command_digest}\n"
            );
            Ok(Some(payload.into_bytes()))
        }
    }
}

#[derive(Debug, PartialEq, Eq)]
pub enum OmniPhysAdapterError<E> {
    InvalidAdmissionDecision,
    Publish(E),
}

/// Couples a fail-closed admission decision to a narrowly scoped simulation
/// publisher. DENY decisions never invoke the publisher.
pub struct OmniPhysTransportAdapter<A, P> {
    admission: A,
    publisher: P,
}

impl<A, P> OmniPhysTransportAdapter<A, P>
where
    A: OmniPhysAdmission,
    P: OmniPhysSimulationPublisher,
{
    pub fn new(admission: A, publisher: P) -> Self {
        Self { admission, publisher }
    }

    fn publish_decision(
        &self,
        decision: &Decision,
    ) -> Result<(), OmniPhysAdapterError<P::Error>> {
        let payload = omni_phys_simulation_envelope(decision)
            .map_err(|_| OmniPhysAdapterError::InvalidAdmissionDecision)?;
        if let Some(payload) = payload {
            self.publisher
                .publish_simulation(OMNI_PHYS_SIMULATION_TOPIC, &payload)
                .map_err(OmniPhysAdapterError::Publish)?;
        }
        Ok(())
    }

    pub fn dispatch(
        &self,
        command: &PhysicalCommand,
        identity: &DeviceIdentity,
        safety: &SafetySnapshot,
        now: u64,
    ) -> Result<Decision, OmniPhysAdapterError<P::Error>> {
        let decision = self.admission.decide(command, identity, safety, now);
        self.publish_decision(&decision)?;
        Ok(decision)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const TEST_CAPABILITY_KEY: &[u8] = b"omni-phys-native-test-key-material-32!";
    const TEST_IDENTITY_KEY: &[u8] = b"omni-phys-identity-test-key-material-32!";

    fn signed_identity(gate: &OmniPhysGate, device_id: &str, tenant_id: &str) -> DeviceIdentity {
        let mut identity = DeviceIdentity {
            device_id: device_id.into(),
            tenant_id: tenant_id.into(),
            credential_digest: "a".repeat(64),
            authenticated: true,
            identity_proof: Vec::new(),
        };
        let mut mac = HmacSha256::new_from_slice(&gate.identity_verification_key).unwrap();
        mac.update(&identity.proof_payload());
        identity.identity_proof = mac.finalize().into_bytes().to_vec();
        identity
    }

    fn setup() -> (OmniPhysGate, DeviceIdentity, SafetySnapshot, PhysicalCommand) {
        let gate = OmniPhysGate::new(
            TEST_CAPABILITY_KEY.to_vec(),
            TEST_IDENTITY_KEY.to_vec(),
        ).unwrap();
        let identity = signed_identity(&gate, "robot_1", "tenant_a");
        let safety = SafetySnapshot {
            emergency_stop_latched:false, watchdog_heartbeat_at:100, watchdog_timeout_secs:5,
            interlocks_closed:vec![true,true], online:true, device_fault:false,
        };
        let capability = gate.issue_capability("tenant_a".into(),"operator_1".into(),"robot_1".into(),
            ["arm.move".to_string()].into_iter().collect(),100,120,"nonce_1".into()).unwrap();
        let command = PhysicalCommand {
            command_id:"cmd_1".into(), tenant_id:"tenant_a".into(), actor_id:"operator_1".into(),
            device_id:"robot_1".into(), action:"arm.move".into(), issued_at:100, capability,
        };
        (gate,identity,safety,command)
    }

    #[test]
    fn durable_replay_store_rejects_reuse_across_gate_instances() {
        let dir = tempfile::tempdir().unwrap();
        let db_path = dir.path().join("omni-phys-replay.sqlite");
        let capability_key = TEST_CAPABILITY_KEY.to_vec();
        let identity_key = TEST_IDENTITY_KEY.to_vec();
        let gate_a = OmniPhysGate::with_replay_db(
            capability_key.clone(), identity_key.clone(), &db_path
        ).unwrap();
        let gate_b = OmniPhysGate::with_replay_db(
            capability_key, identity_key, &db_path
        ).unwrap();
        let identity = signed_identity(&gate_a, "robot_1", "tenant_a");
        let safety = SafetySnapshot {
            emergency_stop_latched: false, watchdog_heartbeat_at: 100,
            watchdog_timeout_secs: 5, interlocks_closed: vec![true, true],
            online: true, device_fault: false,
        };
        let capability = gate_a.issue_capability(
            "tenant_a".into(), "operator_1".into(), "robot_1".into(),
            ["arm.move".to_string()].into_iter().collect(), 100, 120, "nonce_durable".into(),
        ).unwrap();
        let command = PhysicalCommand {
            command_id: "cmd_durable".into(), tenant_id: "tenant_a".into(),
            actor_id: "operator_1".into(), device_id: "robot_1".into(),
            action: "arm.move".into(), issued_at: 100, capability,
        };
        assert!(matches!(gate_a.evaluate(&command, &identity, &safety, 101),
            Decision::AllowSimulation { .. }));
        assert_eq!(gate_b.evaluate(&command, &identity, &safety, 101),
            Decision::Deny(DenyReason::Replay));
    }

    #[test]
    fn durable_replay_store_serializes_competing_instances() {
        use std::sync::{Arc, Barrier};
        use std::thread;

        let dir = tempfile::tempdir().unwrap();
        let db_path = dir.path().join("omni-phys-race.sqlite");
        let capability_key = TEST_CAPABILITY_KEY.to_vec();
        let identity_key = TEST_IDENTITY_KEY.to_vec();
        let gate_a = OmniPhysGate::with_replay_db(
            capability_key.clone(), identity_key.clone(), &db_path
        ).unwrap();
        let gate_b = OmniPhysGate::with_replay_db(
            capability_key, identity_key, &db_path
        ).unwrap();
        let capability = gate_a.issue_capability(
            "tenant_a".into(), "operator_1".into(), "robot_1".into(),
            ["arm.move".to_string()].into_iter().collect(), 100, 120, "nonce_race".into(),
        ).unwrap();
        let command = PhysicalCommand {
            command_id: "cmd_race".into(), tenant_id: "tenant_a".into(),
            actor_id: "operator_1".into(), device_id: "robot_1".into(),
            action: "arm.move".into(), issued_at: 100, capability,
        };
        let identity = signed_identity(&gate_b, "robot_1", "tenant_a");
        let safety = SafetySnapshot {
            emergency_stop_latched: false, watchdog_heartbeat_at: 100,
            watchdog_timeout_secs: 5, interlocks_closed: vec![true, true],
            online: true, device_fault: false,
        };
        let barrier = Arc::new(Barrier::new(2));
        let b1 = Arc::clone(&barrier);
        let b2 = Arc::clone(&barrier);
        let command_a = command.clone();
        let command_b = command;
        let identity_a = identity.clone();
        let identity_b = identity;
        let safety_a = safety.clone();
        let safety_b = safety;
        let first = thread::spawn(move || {
            b1.wait();
            gate_a.evaluate(&command_a, &identity_a, &safety_a, 101)
        });
        let second = thread::spawn(move || {
            b2.wait();
            gate_b.evaluate(&command_b, &identity_b, &safety_b, 101)
        });
        let results = [first.join().unwrap(), second.join().unwrap()];
        let allowed = results.iter().filter(|result|
            matches!(result, Decision::AllowSimulation { .. })).count();
        let replayed = results.iter().filter(|result|
            matches!(result, Decision::Deny(DenyReason::Replay))).count();
        assert_eq!(allowed, 1);
        assert_eq!(replayed, 1);
    }

    #[test]
    fn durable_replay_store_survives_separate_process_restart() {
        use std::process::Command;

        const CHILD_ENV: &str = "OCAF_OMNI_PHYS_REPLAY_CHILD_DB";
        if let Some(db_path) = std::env::var_os(CHILD_ENV) {
            let gate = OmniPhysGate::with_replay_db(
                b"omni-phys-process-capability-key-32!!".to_vec(),
                b"omni-phys-process-identity-key-material-32!".to_vec(),
                db_path,
            ).unwrap();
            let identity = signed_identity(&gate, "robot_process", "tenant_process");
            let safety = SafetySnapshot {
                emergency_stop_latched: false,
                watchdog_heartbeat_at: 100,
                watchdog_timeout_secs: 5,
                interlocks_closed: vec![true],
                online: true,
                device_fault: false,
            };
            let capability = gate.issue_capability(
                "tenant_process".into(),
                "operator_process".into(),
                "robot_process".into(),
                ["arm.move".to_string()].into_iter().collect(),
                100,
                120,
                "nonce_process_restart".into(),
            ).unwrap();
            let command = PhysicalCommand {
                command_id: "command_process_restart".into(),
                tenant_id: "tenant_process".into(),
                actor_id: "operator_process".into(),
                device_id: "robot_process".into(),
                action: "arm.move".into(),
                issued_at: 100,
                capability,
            };
            assert_eq!(
                gate.evaluate(&command, &identity, &safety, 101),
                Decision::Deny(DenyReason::Replay)
            );
            return;
        }

        let directory = tempfile::tempdir().unwrap();
        let db_path = directory.path().join("omni-phys-process-restart.sqlite");
        {
            let gate = OmniPhysGate::with_replay_db(
                b"omni-phys-process-capability-key-32!!".to_vec(),
                b"omni-phys-process-identity-key-material-32!".to_vec(),
                &db_path,
            ).unwrap();
            let identity = signed_identity(&gate, "robot_process", "tenant_process");
            let safety = SafetySnapshot {
                emergency_stop_latched: false,
                watchdog_heartbeat_at: 100,
                watchdog_timeout_secs: 5,
                interlocks_closed: vec![true],
                online: true,
                device_fault: false,
            };
            let capability = gate.issue_capability(
                "tenant_process".into(),
                "operator_process".into(),
                "robot_process".into(),
                ["arm.move".to_string()].into_iter().collect(),
                100,
                120,
                "nonce_process_restart".into(),
            ).unwrap();
            let command = PhysicalCommand {
                command_id: "command_process_restart".into(),
                tenant_id: "tenant_process".into(),
                actor_id: "operator_process".into(),
                device_id: "robot_process".into(),
                action: "arm.move".into(),
                issued_at: 100,
                capability,
            };
            assert!(matches!(
                gate.evaluate(&command, &identity, &safety, 101),
                Decision::AllowSimulation { .. }
            ));
        }

        let status = Command::new(std::env::current_exe().unwrap())
            .arg("durable_replay_store_survives_separate_process_restart")
            .arg("--nocapture")
            .env(CHILD_ENV, &db_path)
            .status()
            .expect("failed to launch separate replay-check process");
        assert!(
            status.success(),
            "separate process did not observe the durable replay entry"
        );
    }

    #[test]
    fn durable_replay_keys_are_scoped_to_tenant_and_device() {
        let dir = tempfile::tempdir().unwrap();
        let db_path = dir.path().join("omni-phys-replay-scope.sqlite");
        let gate = OmniPhysGate::with_replay_db(
            TEST_CAPABILITY_KEY.to_vec(),
            TEST_IDENTITY_KEY.to_vec(),
            &db_path,
        ).unwrap();
        let safety = SafetySnapshot {
            emergency_stop_latched: false,
            watchdog_heartbeat_at: 100,
            watchdog_timeout_secs: 5,
            interlocks_closed: vec![true],
            online: true,
            device_fault: false,
        };
        let make_command = |tenant: &str, device: &str| {
            let capability = gate.issue_capability(
                tenant.into(),
                "operator_1".into(),
                device.into(),
                ["arm.move".to_string()].into_iter().collect(),
                100,
                120,
                "same_nonce".into(),
            ).unwrap();
            let command = PhysicalCommand {
                command_id: "same_command_id".into(),
                tenant_id: tenant.into(),
                actor_id: "operator_1".into(),
                device_id: device.into(),
                action: "arm.move".into(),
                issued_at: 100,
                capability,
            };
            let identity = signed_identity(&gate, device, tenant);
            (command, identity)
        };
        let (command_a, identity_a) = make_command("tenant_a", "robot_1");
        let (command_b, identity_b) = make_command("tenant_b", "robot_1");
        let (command_c, identity_c) = make_command("tenant_a", "robot_2");
        assert!(matches!(
            gate.evaluate(&command_a, &identity_a, &safety, 101),
            Decision::AllowSimulation { .. }
        ));
        assert!(matches!(
            gate.evaluate(&command_b, &identity_b, &safety, 101),
            Decision::AllowSimulation { .. }
        ));
        assert!(matches!(
            gate.evaluate(&command_c, &identity_c, &safety, 101),
            Decision::AllowSimulation { .. }
        ));
        assert_eq!(
            gate.evaluate(&command_a, &identity_a, &safety, 101),
            Decision::Deny(DenyReason::Replay)
        );
    }

    #[test]
    fn durable_replay_store_rejects_legacy_unscoped_entries() {
        let directory = tempfile::tempdir().unwrap();
        let db_path = directory.path().join("legacy-replay.sqlite");
        let gate = OmniPhysGate::with_replay_db(
            TEST_CAPABILITY_KEY.to_vec(),
            TEST_IDENTITY_KEY.to_vec(),
            &db_path,
        ).unwrap();
        {
            let connection = rusqlite::Connection::open(&db_path).unwrap();
            connection.execute(
                "INSERT INTO omni_phys_replay(replay_key,first_seen_at) VALUES(?1,?2)",
                ("nonce:legacy_nonce", 100_i64),
            ).unwrap();
        }
        let identity = signed_identity(&gate, "robot_1", "tenant_a");
        let safety = SafetySnapshot {
            emergency_stop_latched: false, watchdog_heartbeat_at: 100, watchdog_timeout_secs: 5,
            interlocks_closed: vec![true], online: true, device_fault: false,
        };
        let capability = gate.issue_capability(
            "tenant_a".into(), "operator_1".into(), "robot_1".into(),
            ["arm.move".to_string()].into_iter().collect(), 100, 120, "legacy_nonce".into(),
        ).unwrap();
        let command = PhysicalCommand {
            command_id: "legacy_command".into(), tenant_id: "tenant_a".into(),
            actor_id: "operator_1".into(), device_id: "robot_1".into(),
            action: "arm.move".into(), issued_at: 100, capability,
        };
        assert_eq!(
            gate.evaluate(&command, &identity, &safety, 101),
            Decision::Deny(DenyReason::Replay)
        );
    }
    #[test]
    fn unavailable_durable_replay_store_fails_closed() {
        let dir = tempfile::tempdir().unwrap();
        let invalid_path = dir.path().join("missing-parent").join("store.sqlite");
        assert_eq!(
            OmniPhysGate::with_replay_db(
                TEST_CAPABILITY_KEY.to_vec(),
                TEST_IDENTITY_KEY.to_vec(),
                invalid_path
            ).err(),
            Some(DenyReason::ReplayStoreUnavailable)
        );
    }

    #[test]
    fn valid_command_is_simulation_only_and_replay_is_denied() {
        let (gate,identity,safety,command)=setup();
        assert!(matches!(gate.evaluate(&command,&identity,&safety,101),Decision::AllowSimulation{..}));
        assert_eq!(gate.evaluate(&command,&identity,&safety,101),Decision::Deny(DenyReason::Replay));
    }

    #[test]
    fn emergency_stop_and_interlocks_fail_closed() {
        let (gate,identity,mut safety,command)=setup();
        safety.emergency_stop_latched=true;
        assert_eq!(gate.evaluate(&command,&identity,&safety,101),Decision::Deny(DenyReason::EmergencyStop));
        safety.emergency_stop_latched=false;
        safety.interlocks_closed[0]=false;
        assert_eq!(gate.evaluate(&command,&identity,&safety,101),Decision::Deny(DenyReason::InterlockOpen));
    }

    #[test]
    fn tenant_device_and_authentication_are_bound() {
        let (gate,mut identity,safety,command)=setup();
        identity.authenticated=false;
        assert_eq!(gate.evaluate(&command,&identity,&safety,101),Decision::Deny(DenyReason::DeviceUnauthenticated));
        identity.authenticated=true;
        identity.tenant_id="tenant_b".into();
        assert_eq!(gate.evaluate(&command,&identity,&safety,101),Decision::Deny(DenyReason::TenantMismatch));
    }

    #[test]
    fn unsigned_and_tampered_device_identity_proofs_are_denied() {
        let (gate, identity, safety, command) = setup();

        let mut unsigned = identity.clone();
        unsigned.identity_proof.clear();
        assert_eq!(
            gate.evaluate(&command, &unsigned, &safety, 101),
            Decision::Deny(DenyReason::DeviceUnauthenticated)
        );

        let mut tampered = identity.clone();
        tampered.identity_proof[0] ^= 0x80;
        assert_eq!(
            gate.evaluate(&command, &tampered, &safety, 101),
            Decision::Deny(DenyReason::DeviceUnauthenticated)
        );
    }

    #[test]
    fn signed_device_identity_proof_cannot_be_transplanted_to_another_device() {
        let (gate, identity, safety, command) = setup();
        let mut transplanted_identity = identity.clone();
        transplanted_identity.device_id = "robot_2".into();

        let capability = gate.issue_capability(
            "tenant_a".into(),
            "operator_1".into(),
            "robot_2".into(),
            ["arm.move".to_string()].into_iter().collect(),
            100,
            120,
            "nonce_robot_2".into(),
        ).unwrap();
        let mut transplanted_command = command.clone();
        transplanted_command.device_id = "robot_2".into();
        transplanted_command.capability = capability;

        assert_eq!(
            gate.evaluate(&transplanted_command, &transplanted_identity, &safety, 101),
            Decision::Deny(DenyReason::DeviceUnauthenticated)
        );

        let mut changed_credential = identity.clone();
        changed_credential.credential_digest = "b".repeat(64);
        assert_eq!(
            gate.evaluate(&command, &changed_credential, &safety, 101),
            Decision::Deny(DenyReason::DeviceUnauthenticated)
        );

        let mut malformed_credential = identity.clone();
        malformed_credential.credential_digest = "not-a-sha256".into();
        assert_eq!(
            gate.evaluate(&command, &malformed_credential, &safety, 101),
            Decision::Deny(DenyReason::DeviceUnauthenticated)
        );
    }

    #[test]
    fn identity_proof_from_untrusted_authority_key_is_denied() {
        let (gate, mut identity, safety, command) = setup();
        let foreign_key = b"omni-phys-foreign-identity-key-material-32!";
        let mut mac = HmacSha256::new_from_slice(foreign_key).unwrap();
        mac.update(&identity.proof_payload());
        identity.identity_proof = mac.finalize().into_bytes().to_vec();
        assert_eq!(
            gate.evaluate(&command, &identity, &safety, 101),
            Decision::Deny(DenyReason::DeviceUnauthenticated)
        );
    }

    #[test]
    fn identity_proof_key_cannot_sign_physical_capabilities() {
        let (gate, identity, safety, mut command) = setup();
        command.capability.signature = identity.identity_proof.clone();
        assert_eq!(
            gate.evaluate(&command, &identity, &safety, 101),
            Decision::Deny(DenyReason::InvalidCapability)
        );
    }

    #[test]
    fn gate_rejects_reused_capability_and_identity_keys() {
        let shared_key = b"omni-phys-shared-test-key-material-32!!".to_vec();
        assert_eq!(
            OmniPhysGate::new(shared_key.clone(), shared_key).err(),
            Some(DenyReason::InvalidCapability)
        );
    }

    #[test]
    fn capability_tampering_and_watchdog_expiry_are_denied() {
        let (gate,identity,mut safety,mut command)=setup();
        command.capability.actions.insert("arm.calibrate".into());
        assert_eq!(gate.evaluate(&command,&identity,&safety,101),Decision::Deny(DenyReason::InvalidCapability));
        let (_,identity,mut safety,command)=setup();
        safety.watchdog_heartbeat_at=1;
        assert_eq!(gate.evaluate(&command,&identity,&safety,101),Decision::Deny(DenyReason::WatchdogExpired));
    }
    struct DenyAllAdmission;

    impl OmniPhysAdmission for DenyAllAdmission {
        fn decide(
            &self,
            _command: &PhysicalCommand,
            _identity: &DeviceIdentity,
            _safety: &SafetySnapshot,
            _now: u64,
        ) -> Decision {
            Decision::Deny(DenyReason::Offline)
        }
    }

    struct CapturingSimulationPublisher {
        messages: std::sync::Arc<std::sync::Mutex<Vec<(&'static str, Vec<u8>)>>>,
        fail: bool,
    }

    impl OmniPhysSimulationPublisher for CapturingSimulationPublisher {
        type Error = &'static str;

        fn publish_simulation(
            &self,
            topic: &'static str,
            payload: &[u8],
        ) -> Result<(), Self::Error> {
            if self.fail {
                return Err("simulated transport failure");
            }
            self.messages
                .lock()
                .unwrap()
                .push((topic, payload.to_vec()));
            Ok(())
        }
    }

    #[test]
    fn simulation_adapter_dispatches_only_gate_admitted_commands() {
        let gate = OmniPhysGate::new(
            b"omni-phys-adapter-capability-key-32!!".to_vec(),
            b"omni-phys-adapter-identity-key-material-32!".to_vec(),
        ).unwrap();
        let identity = signed_identity(&gate, "robot_adapter", "tenant_adapter");
        let safety = SafetySnapshot {
            emergency_stop_latched: false,
            watchdog_heartbeat_at: 100,
            watchdog_timeout_secs: 5,
            interlocks_closed: vec![true],
            online: true,
            device_fault: false,
        };
        let capability = gate.issue_capability(
            "tenant_adapter".into(),
            "operator_adapter".into(),
            "robot_adapter".into(),
            ["arm.move".to_string()].into_iter().collect(),
            100,
            120,
            "nonce_adapter".into(),
        ).unwrap();
        let command = PhysicalCommand {
            command_id: "command_adapter".into(),
            tenant_id: "tenant_adapter".into(),
            actor_id: "operator_adapter".into(),
            device_id: "robot_adapter".into(),
            action: "arm.move".into(),
            issued_at: 100,
            capability,
        };
        let messages = std::sync::Arc::new(std::sync::Mutex::new(Vec::new()));
        let adapter = OmniPhysTransportAdapter::new(
            gate,
            CapturingSimulationPublisher { messages: messages.clone(), fail: false },
        );
        let first = adapter.dispatch(&command, &identity, &safety, 101).unwrap();
        assert!(matches!(first, Decision::AllowSimulation { .. }));
        let second = adapter.dispatch(&command, &identity, &safety, 101).unwrap();
        assert_eq!(second, Decision::Deny(DenyReason::Replay));
        let captured = messages.lock().unwrap();
        assert_eq!(captured.len(), 1);
        assert_eq!(captured[0].0, OMNI_PHYS_SIMULATION_TOPIC);
    }
    #[test]
    fn simulation_adapter_denial_never_publishes() {
        let messages = std::sync::Arc::new(std::sync::Mutex::new(Vec::new()));
        let adapter = OmniPhysTransportAdapter::new(
            DenyAllAdmission,
            CapturingSimulationPublisher {
                messages: messages.clone(),
                fail: false,
            },
        );
        adapter
            .publish_decision(&Decision::Deny(DenyReason::Offline))
            .unwrap();
        assert!(messages.lock().unwrap().is_empty());
    }

    #[test]
    fn simulation_adapter_publishes_only_fixed_simulation_envelope() {
        let messages = std::sync::Arc::new(std::sync::Mutex::new(Vec::new()));
        let adapter = OmniPhysTransportAdapter::new(
            DenyAllAdmission,
            CapturingSimulationPublisher {
                messages: messages.clone(),
                fail: false,
            },
        );
        let digest = "a".repeat(64);
        adapter
            .publish_decision(&Decision::AllowSimulation {
                command_digest: digest.clone(),
            })
            .unwrap();
        let captured = messages.lock().unwrap();
        assert_eq!(captured.len(), 1);
        assert_eq!(captured[0].0, OMNI_PHYS_SIMULATION_TOPIC);
        let payload = std::str::from_utf8(&captured[0].1).unwrap();
        assert!(payload.contains("mode=SIMULATION_ONLY"));
        assert!(payload.contains(&format!("command_digest={digest}")));
        assert!(!payload.contains("command_id="));
        assert!(!payload.contains("actuator="));
    }

    #[test]
    fn simulation_adapter_rejects_malformed_admission_digest() {
        let messages = std::sync::Arc::new(std::sync::Mutex::new(Vec::new()));
        let adapter = OmniPhysTransportAdapter::new(
            DenyAllAdmission,
            CapturingSimulationPublisher {
                messages: messages.clone(),
                fail: false,
            },
        );
        let result = adapter.publish_decision(&Decision::AllowSimulation {
            command_digest: "not-a-sha256".into(),
        });
        assert!(matches!(
            result,
            Err(OmniPhysAdapterError::InvalidAdmissionDecision)
        ));
        assert!(messages.lock().unwrap().is_empty());
    }

    #[test]
    fn simulation_adapter_propagates_transport_failure() {
        let messages = std::sync::Arc::new(std::sync::Mutex::new(Vec::new()));
        let adapter = OmniPhysTransportAdapter::new(
            DenyAllAdmission,
            CapturingSimulationPublisher {
                messages,
                fail: true,
            },
        );
        let result = adapter.publish_decision(&Decision::AllowSimulation {
            command_digest: "b".repeat(64),
        });
        assert!(matches!(
            result,
            Err(OmniPhysAdapterError::Publish("simulated transport failure"))
        ));
    }

}
