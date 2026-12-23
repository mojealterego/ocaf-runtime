#![cfg(feature = "zenoh")]

use std::net::TcpListener;
use std::time::Duration;

use hmac::{Hmac, Mac};
use sha2::Sha256;

use ocaf_runtime::omni_phys::{
    Decision, DenyReason, DeviceIdentity, OmniPhysGate, PhysicalCommand, SafetySnapshot,
    OMNI_PHYS_SIMULATION_TOPIC,
};
use ocaf_runtime::transport::{ZenohOmniPhysSimulationAdapter, ZenohTransport};

type HmacSha256 = Hmac<Sha256>;

fn signed_identity(key: &[u8], device_id: &str, tenant_id: &str) -> DeviceIdentity {
    let mut identity = DeviceIdentity {
        device_id: device_id.into(),
        tenant_id: tenant_id.into(),
        credential_digest: "a".repeat(64),
        authenticated: true,
        identity_proof: Vec::new(),
    };
    let canonical = format!(
        "ocaf-omni-phys-device-identity-v1\n{}\n{}\n{}",
        identity.tenant_id, identity.device_id, identity.credential_digest
    );
    let mut mac = HmacSha256::new_from_slice(key).expect("valid HMAC key");
    mac.update(canonical.as_bytes());
    identity.identity_proof = mac.finalize().into_bytes().to_vec();
    identity
}

/// Verifies a real local two-session Zenoh publish while keeping OmniPhys
/// strictly simulation-only. DENY and replay decisions must not publish.
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn omni_phys_publishes_only_valid_simulation_envelopes_over_zenoh() -> anyhow::Result<()> {
    let reserved = TcpListener::bind("127.0.0.1:0")?;
    let port = reserved.local_addr()?.port();
    drop(reserved);

    let peer_config = zenoh::Config::from_json5(&format!(
        r#"{{mode:"peer",listen:{{endpoints:["tcp/127.0.0.1:{port}"]}},scouting:{{multicast:{{enabled:false}}}}}}"#
    ))
    .map_err(|error| anyhow::anyhow!("Zenoh peer config: {error}"))?;
    let client_config = zenoh::Config::from_json5(&format!(
        r#"{{mode:"client",connect:{{endpoints:["tcp/127.0.0.1:{port}"]}},scouting:{{multicast:{{enabled:false}}}}}}"#
    ))
    .map_err(|error| anyhow::anyhow!("Zenoh client config: {error}"))?;

    let transport = ZenohTransport::connect_with_config(peer_config).await?;
    let subscriber_session = zenoh::open(client_config)
        .await
        .map_err(|error| anyhow::anyhow!("open Zenoh subscriber session: {error}"))?;
    let mut subscriber = subscriber_session
        .declare_subscriber(OMNI_PHYS_SIMULATION_TOPIC)
        .await
        .map_err(|error| anyhow::anyhow!("declare fixed simulation subscriber: {error}"))?;

    tokio::time::sleep(Duration::from_millis(350)).await;

    let directory = tempfile::tempdir()?;
    let replay_path = directory.path().join("omni-phys-zenoh-replay.sqlite");
    let capability_signing_key = b"omni-phys-zenoh-capability-key-32!!".to_vec();
    let identity_verification_key = b"omni-phys-zenoh-identity-key-material-32!".to_vec();
    let gate = OmniPhysGate::with_replay_db(
        capability_signing_key,
        identity_verification_key.clone(),
        &replay_path,
    ).map_err(|reason| anyhow::anyhow!("open durable replay gate: {reason:?}"))?;

    let identity = signed_identity(
        &identity_verification_key,
        "robot_zenoh_1",
        "tenant_zenoh_a",
    );
    let unauthenticated = DeviceIdentity {
        authenticated: false,
        ..identity.clone()
    };
    let safety = SafetySnapshot {
        emergency_stop_latched: false,
        watchdog_heartbeat_at: 100,
        watchdog_timeout_secs: 5,
        interlocks_closed: vec![true, true],
        online: true,
        device_fault: false,
    };
    let capability = gate.issue_capability(
        "tenant_zenoh_a".into(),
        "operator_zenoh_1".into(),
        "robot_zenoh_1".into(),
        ["arm.move".to_string()].into_iter().collect(),
        100,
        120,
        "nonce_zenoh_0001".into(),
    ).map_err(|reason| anyhow::anyhow!("issue simulation capability: {reason:?}"))?;
    let command = PhysicalCommand {
        command_id: "command_zenoh_0001".into(),
        tenant_id: "tenant_zenoh_a".into(),
        actor_id: "operator_zenoh_1".into(),
        device_id: "robot_zenoh_1".into(),
        action: "arm.move".into(),
        issued_at: 100,
        capability,
    };

    let adapter = ZenohOmniPhysSimulationAdapter::new(gate, transport);

    let denied = adapter.dispatch(&command, &unauthenticated, &safety, 101).await?;
    assert_eq!(denied, Decision::Deny(DenyReason::DeviceUnauthenticated));
    match tokio::time::timeout(Duration::from_millis(150), subscriber.recv_async()).await {
        Err(_) => {}
        Ok(Ok(_)) => anyhow::bail!("an unauthenticated OmniPhys request published a simulation message"),
        Ok(Err(error)) => anyhow::bail!("Zenoh subscriber failed: {error}"),
    }

    let mut emergency_stopped = safety.clone();
    emergency_stopped.emergency_stop_latched = true;
    let estopped = adapter.dispatch(&command, &identity, &emergency_stopped, 101).await?;
    assert_eq!(estopped, Decision::Deny(DenyReason::EmergencyStop));
    match tokio::time::timeout(Duration::from_millis(150), subscriber.recv_async()).await {
        Err(_) => {}
        Ok(Ok(_)) => anyhow::bail!("an E-STOP-latched request published a simulation message"),
        Ok(Err(error)) => anyhow::bail!("Zenoh subscriber failed: {error}"),
    }

    let mut open_interlock = safety.clone();
    open_interlock.interlocks_closed = vec![false];
    let interlocked = adapter.dispatch(&command, &identity, &open_interlock, 101).await?;
    assert_eq!(interlocked, Decision::Deny(DenyReason::InterlockOpen));
    match tokio::time::timeout(Duration::from_millis(150), subscriber.recv_async()).await {
        Err(_) => {}
        Ok(Ok(_)) => anyhow::bail!("an open-interlock request published a simulation message"),
        Ok(Err(error)) => anyhow::bail!("Zenoh subscriber failed: {error}"),
    }

    let allowed = adapter.dispatch(&command, &identity, &safety, 101).await?;
    let command_digest = match allowed {
        Decision::AllowSimulation { command_digest } => command_digest,
        other => anyhow::bail!("expected simulation admission, received {other:?}"),
    };
    let sample = tokio::time::timeout(Duration::from_secs(3), subscriber.recv_async())
        .await
        .map_err(|error| anyhow::anyhow!("timed out waiting for Zenoh simulation envelope: {error}"))?
        .map_err(|error| anyhow::anyhow!("Zenoh subscriber failed: {error}"))?;
    let received = String::from_utf8(sample.payload().to_bytes().to_vec())?;
    let expected = format!(
        "OCAF_SIM_V1\nmode=SIMULATION_ONLY\ncommand_digest={command_digest}\n"
    );
    assert_eq!(received, expected);
    assert!(!received.contains("arm.move"));
    assert!(!received.contains("robot_zenoh_1"));

    let replay = adapter.dispatch(&command, &identity, &safety, 102).await?;
    assert_eq!(replay, Decision::Deny(DenyReason::Replay));
    match tokio::time::timeout(Duration::from_millis(150), subscriber.recv_async()).await {
        Err(_) => {}
        Ok(Ok(_)) => anyhow::bail!("a replayed OmniPhys request published a simulation message"),
        Ok(Err(error)) => anyhow::bail!("Zenoh subscriber failed: {error}"),
    }

    Ok(())
}
