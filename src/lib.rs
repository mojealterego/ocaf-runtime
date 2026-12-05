pub mod auth;
pub mod builder_cloud;
pub mod builder_core;
pub mod builder_http;
pub mod builder_store;
pub mod cluster;
pub mod coordinator;
pub mod engineering_factory;
pub mod executor;
pub mod jobs;
pub mod metrics;
pub mod omas_policy;
pub mod omas_signed;
pub mod ops;
pub mod registry;
pub mod rpc;
pub mod runtime;
pub mod sink;

#[cfg(feature = "zenoh")]
pub mod transport;

pub mod transport_policy;

pub mod agent_fleet;

pub mod omas_server;

pub mod omat_server;

pub mod stage043_signed_manifest;

pub mod stage043_store;

pub mod stage043_signed_agent;

pub mod microvm_lifecycle;

pub mod firecracker_ebpf_contract;

pub mod stage_ledger;

pub mod postgres_ha_contract;

pub mod stage040_interhost_contract;

pub mod reliability_recovery;

pub mod deterministic_fault_simulator;

pub mod stage041_recovery_contract;

pub mod stage043_agent_store;
pub mod stage043_mtls_admission;

pub mod stage043_omat_route;

#[cfg(feature = "zenoh")]
pub mod stage043_omat_discovery;
#[cfg(feature = "zenoh")]
pub mod stage043_omat_revoke_zenoh;
#[cfg(feature = "zenoh")]
pub mod stage043_omat_zenoh;
pub mod stage044_oauth;
pub mod stage044_omat_authz;
pub mod stage044_secret_broker;

pub mod stage044_oidc;

pub mod stage044_vault;

pub mod stage044_vault_broker;

pub mod stage044_provider_refresh;

pub mod sasos_capability;

pub mod sasos_service_adapters;

pub mod document_state;

pub mod document_store;

pub mod governance_contract;

pub mod retrieval_quality;

pub mod hybrid_retrieval;

pub mod governance_journal;

pub mod finops_ledger;

pub mod omnidev_workflow;

pub mod compliance_evidence;

pub mod contract_obligations;

pub mod mcp_registry_integrity;

pub mod claim_ledger_verifier;

pub mod document_function_dag;

pub mod model_router;

pub mod gguf_header;

pub mod voice_narrative_firewall;

pub mod collaboration_tracker;

pub mod agentic_prompt_dsl;

pub mod compound_reasoning;

pub mod collaboration_store;

pub mod om_engine;

pub mod task_cas;

pub mod task_cas_sqlite;

pub mod trs_cover_traffic;
pub mod trs_digital_life;
pub mod trs_digital_life_durable;
pub mod trs_digital_life_session;
pub mod trs_dtn;
pub mod trs_dtn_reliable;
pub mod trs_geometry;
pub mod trs_math;
pub mod trs_seal;
pub mod trs_seal_sqlite;
pub mod trs_traffic;

pub mod trs_dtn_sqlite;

pub mod procurement_scout;

pub mod evidence_gate;

pub mod stage_evidence_bridge;

pub mod architect_research_schedule;

pub mod architect_evolution_approval;

pub mod architect_workflow_bridge;

pub mod architect_research_evidence;

pub mod architect_research_finalizer;

pub mod architect_https_source_fetch;

pub mod architect_source_archive;

pub mod omega_gateway_omat;

pub mod gateway_graph_rag;

pub mod omega_x_evolution;
