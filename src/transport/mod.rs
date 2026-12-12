pub mod rpc;
pub mod sink;
#[cfg(feature = "tls-bound")]
pub mod tls_bound;

use anyhow::Context;
use serde_json::Value;
use std::sync::Arc;

use crate::executor::{ExecutionContext, ToolError, ToolExecutor};
use crate::registry::ToolManifest;

/// Only opens a Zenoh session. Tool discovery, pub/sub and remote execution
/// still require explicit protocol integration.
#[derive(Debug, Clone)]
pub struct ZenohTransport {
    session: Arc<zenoh::Session>,
}

impl ZenohTransport {
    pub async fn connect() -> anyhow::Result<Self> {
        Self::connect_with_config(zenoh::Config::default()).await
    }

    pub async fn connect_with_config(config: zenoh::Config) -> anyhow::Result<Self> {
        let session = Arc::new(
            zenoh::open(config)
                .await
                .map_err(|error| anyhow::anyhow!("failed to open Zenoh session: {error}"))?,
        );
        Ok(Self { session })
    }

    pub fn session(&self) -> Arc<zenoh::Session> {
        Arc::clone(&self.session)
    }
}

pub struct EchoTool;

#[async_trait::async_trait]
impl ToolExecutor for EchoTool {
    async fn execute(&self, args: Value, _ctx: &ExecutionContext) -> Result<Value, ToolError> {
        let message = args
            .get("message")
            .and_then(|v| v.as_str())
            .ok_or_else(|| ToolError::Validation("message must be a string".into()))?;
        Ok(serde_json::json!({
            "status": "ok",
            "message": format!("processed: {}", message),
            "received": args,
        }))
    }
}

/// This is a FREE local demonstration. It does not request, issue or validate
/// a Lightning invoice or an L402 credential.
pub fn pricing_tool_manifest() -> ToolManifest {
    ToolManifest {
        name: "demo_echo".to_string(),
        description: "Returns a deterministic echo payload in the local runtime".to_string(),
        input_schema: serde_json::json!({
            "type": "object",
            "properties": {"message": {"type": "string"}},
            "required": ["message"],
            "additionalProperties": false
        }),
        output_schema: serde_json::json!({
            "type": "object",
            "properties": {
                "status": {"type": "string"},
                "message": {"type": "string"},
                "received": {"type": "object"}
            },
            "required": ["status", "message", "received"]
        }),
        cost_sats: 0,
        permissions: vec![],
        timeout_ms: 250,
        enabled: true,
    }
}

/// Native Zenoh adapter for the OmniPhys simulation-only envelope.
///
/// This adapter can publish only the fixed simulation topic. It deliberately
/// has no API accepting a caller-supplied key expression or actuator command.
pub struct ZenohOmniPhysSimulationAdapter {
    gate: crate::omni_phys::OmniPhysGate,
    transport: ZenohTransport,
}

impl ZenohOmniPhysSimulationAdapter {
    pub fn new(
        gate: crate::omni_phys::OmniPhysGate,
        transport: ZenohTransport,
    ) -> Self {
        Self { gate, transport }
    }

    pub async fn dispatch(
        &self,
        command: &crate::omni_phys::PhysicalCommand,
        identity: &crate::omni_phys::DeviceIdentity,
        safety: &crate::omni_phys::SafetySnapshot,
        now: u64,
    ) -> anyhow::Result<crate::omni_phys::Decision> {
        let decision = self.gate.evaluate(command, identity, safety, now);
        let payload = crate::omni_phys::omni_phys_simulation_envelope(&decision)
            .map_err(|_| anyhow::anyhow!("OmniPhys produced an invalid simulation envelope"))?;

        if let Some(payload) = payload {
            let session = self.transport.session();
            session
                .put(crate::omni_phys::OMNI_PHYS_SIMULATION_TOPIC, payload)
                .await
                .context("failed to publish OmniPhys simulation envelope through Zenoh")?;
        }

        Ok(decision)
    }
}

