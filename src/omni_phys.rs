//! OmniPhys 0.66 native fail-closed authorization contract.
//! This is a host-side safety gate. It does not publish Zenoh commands or
//! actuate hardware; a production adapter must preserve this boundary.
use hmac::{Hmac, Mac};
use sha2::{Digest, Sha256};
use std::collections::{BTreeSet, HashSet};
use std::sync::Mutex;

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
    pub authenticated: bool,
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
    signing_key: Vec<u8>,
    consumed: Mutex<HashSet<String>>,
}

impl OmniPhysGate {
    pub fn new(signing_key: Vec<u8>) -> Result<Self, DenyReason> {
        if signing_key.len() < 32 {
            return Err(DenyReason::InvalidCapability);
        }
        Ok(Self { signing_key, consumed: Mutex::new(HashSet::new()) })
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
        if now == 0 || !valid_id(&command.command_id) || !valid_id(&command.tenant_id)
            || !valid_id(&command.actor_id) || !valid_id(&command.device_id)
            || !valid_id(&command.action) || command.issued_at == 0 {
            return deny(DenyReason::InvalidInput);
        }
        if !identity.authenticated {
            return deny(DenyReason::DeviceUnauthenticated);
        }
        if !valid_id(&identity.device_id) || !valid_id(&identity.tenant_id)
            || identity.device_id != command.device_id
            || identity.tenant_id != command.tenant_id {
            return deny(DenyReason::TenantMismatch);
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
        if cap.issued_at == 0 || cap.expires_at <= now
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

        let mut consumed = match self.consumed.lock() {
            Ok(guard) => guard,
            Err(_) => return deny(DenyReason::ReplayStoreUnavailable),
        };
        let nonce_key = format!("nonce:{}", cap.nonce);
        let command_key = format!("command:{}", command.command_id);
        if consumed.contains(&nonce_key) || consumed.contains(&command_key) {
            return deny(DenyReason::Replay);
        }
        consumed.insert(nonce_key);
        consumed.insert(command_key);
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

#[cfg(test)]
mod tests {
    use super::*;

    fn setup() -> (OmniPhysGate, DeviceIdentity, SafetySnapshot, PhysicalCommand) {
        let gate = OmniPhysGate::new(b"omni-phys-native-test-key-material-32!".to_vec()).unwrap();
        let identity = DeviceIdentity { device_id:"robot_1".into(), tenant_id:"tenant_a".into(), authenticated:true };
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
    fn capability_tampering_and_watchdog_expiry_are_denied() {
        let (gate,identity,mut safety,mut command)=setup();
        command.capability.actions.insert("arm.calibrate".into());
        assert_eq!(gate.evaluate(&command,&identity,&safety,101),Decision::Deny(DenyReason::InvalidCapability));
        let (_,identity,mut safety,command)=setup();
        safety.watchdog_heartbeat_at=1;
        assert_eq!(gate.evaluate(&command,&identity,&safety,101),Decision::Deny(DenyReason::WatchdogExpired));
    }
}
