//! OMEGA-X Evolution offline workflow research boundary.
//! No agent source changes, production admission, or independent proof of
//! engine installation identity. Only a trusted host may configure the
//! immutable interpreter environment and provide the authenticated tenant.

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    cmp::Ordering, collections::HashSet, io, path::PathBuf, process::Stdio, time::Duration,
};
use thiserror::Error;
use tokio::{io::{AsyncRead, AsyncReadExt}, process::Command, time::timeout};

pub const OMEGA_X_REFERENCE_COMMIT: &str = "e33df08418ff3ccdd71c85c0c71a57d04dfb4202";
const MAX_REPORT_BYTES: usize = 256 * 1024;
const MAX_STDERR_BYTES: usize = 16 * 1024;
const CREDIT_BUDGET: u64 = 1000;
const MAX_HISTORY: usize = 24;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ResearchRequest {
    pub tenant: String,
    pub workflow_id: String,
    pub agent_id: String,
    pub base_commit: String,
    pub rounds: u32,
    pub population: u32,
    pub generations: u32,
    pub seed: u32,
}

#[derive(Debug, Error)]
pub enum EvolutionError {
    #[error("invalid research request or trusted configuration")]
    Invalid,
    #[error("authenticated tenant mismatch")]
    Denied,
    #[error("OMEGA-X research deadline exceeded")]
    Timeout,
    #[error("OMEGA-X process failed; no fallback")]
    EngineFailed,
    #[error("invalid or inconsistent research report")]
    InvalidReport,
    #[error(transparent)]
    Io(#[from] io::Error),
    #[error(transparent)]
    Json(#[from] serde_json::Error),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Deserialize)]
#[serde(rename_all = "snake_case")]
enum Operator {
    // Declaration order is Python lexical order, not proposal order.
    Ratio,
    Refine,
    Sample,
    Simplify,
    Symmetry,
}

#[derive(Debug, PartialEq, Eq, Hash, Deserialize)]
#[serde(deny_unknown_fields)]
struct Workflow {
    operators: Vec<Operator>,
    attempts: u32,
}

impl Workflow {
    fn valid(&self) -> bool {
        (1..=8).contains(&self.operators.len()) && (1..=4).contains(&self.attempts)
    }
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct HistoryEntry {
    round: u32,
    workflow: Workflow,
    training: Vec<[f64; 3]>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Report {
    training_seeds: Vec<u32>,
    validation_seeds: Vec<u32>,
    history: Vec<HistoryEntry>,
    evaluated_workflows: usize,
    challenger: Workflow,
    validation_baseline: Vec<[f64; 3]>,
    validation_challenger: Vec<[f64; 3]>,
    promoted: bool,
    selected: Option<Workflow>,
    total_run_budget_bound: u64,
}

fn valid_id(value: &str) -> bool {
    !value.is_empty() && value.len() <= 96
        && value.bytes().all(|b| b.is_ascii_alphanumeric() || b"_.:-".contains(&b))
        && value != "." && value != ".."
}

fn validate_request(trusted_tenant: &str, r: &ResearchRequest) -> Result<(), EvolutionError> {
    if trusted_tenant != r.tenant {
        return Err(EvolutionError::Denied);
    }
    if !valid_id(&r.tenant) || !valid_id(&r.workflow_id) || !valid_id(&r.agent_id)
        || r.base_commit.len() != 40
        || !r.base_commit.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        || !(1..=4).contains(&r.rounds) || !(2..=6).contains(&r.population)
        || !(1..=4).contains(&r.generations)
    {
        return Err(EvolutionError::Invalid);
    }
    Ok(())
}

fn metrics_valid(rows: &[[f64; 3]]) -> bool {
    rows.len() == 2
        && rows.iter().all(|v| {
            v.iter().all(|n| n.is_finite())
                && (0.0..=1.0).contains(&v[0])
                && (v[1] == -1.0 || (0.0..=1.0).contains(&v[1]))
                && (0.0..=CREDIT_BUDGET as f64).contains(&v[2])
                && v[2].fract() == 0.0
        })
}

fn sum_metric(entry: &HistoryEntry, index: usize) -> f64 {
    entry.training.iter().map(|v| v[index]).sum()
}

fn rank(a: &HistoryEntry, b: &HistoryEntry) -> Ordering {
    // All inputs are validated finite and bounded before comparison.
    // Python tuple: score, holdout, -spent, -operator count, -attempts, operators.
    let cmp = |x: f64, y: f64| x.partial_cmp(&y).unwrap_or(Ordering::Equal);
    cmp(sum_metric(a, 0), sum_metric(b, 0))
        .then_with(|| cmp(sum_metric(a, 1), sum_metric(b, 1)))
        .then_with(|| cmp(sum_metric(b, 2), sum_metric(a, 2)))
        .then_with(|| b.workflow.operators.len().cmp(&a.workflow.operators.len()))
        .then_with(|| b.workflow.attempts.cmp(&a.workflow.attempts))
        .then_with(|| a.workflow.operators.cmp(&b.workflow.operators))
}

/// Recomputes the upstream training selection and promotion predicates on
/// reported metrics. Consistency is not independent evaluation or attestation.
pub fn validate_research_report(
    trusted_tenant: &str,
    r: &ResearchRequest,
    bytes: &[u8],
) -> Result<bool, EvolutionError> {
    validate_request(trusted_tenant, r)?;
    if bytes.is_empty() || bytes.len() > MAX_REPORT_BYTES {
        return Err(EvolutionError::InvalidReport);
    }
    let report: Report = serde_json::from_slice(bytes)?;
    let bound = (u64::from(r.rounds) * u64::from(r.population) * 2 + 4) * CREDIT_BUDGET;
    if report.training_seeds.as_slice() != [5, 7]
        || report.validation_seeds.as_slice() != [11, 13]
        || report.total_run_budget_bound != bound
        || report.history.is_empty()
        || report.history.len() > MAX_HISTORY
        || report.history.len() > (r.rounds * r.population) as usize
        || report.evaluated_workflows != report.history.len()
        || !report.challenger.valid()
        || !metrics_valid(&report.validation_baseline)
        || !metrics_valid(&report.validation_challenger)
    {
        return Err(EvolutionError::InvalidReport);
    }

    let mut seen = HashSet::new();
    let mut per_round = [0u32; 4];
    let mut previous = 0;
    for entry in &report.history {
        if entry.round >= r.rounds
            || entry.round < previous
            || !entry.workflow.valid()
            || !metrics_valid(&entry.training)
            || !seen.insert(&entry.workflow)
        {
            return Err(EvolutionError::InvalidReport);
        }
        previous = entry.round;
        per_round[entry.round as usize] += 1;
        if per_round[entry.round as usize] > r.population {
            return Err(EvolutionError::InvalidReport);
        }
    }
    // The upstream initializes sample and ratio unconditionally.
    for op in [Operator::Sample, Operator::Ratio] {
        if !report.history.iter().any(|entry| {
            entry.round == 0
                && entry.workflow.operators.as_slice() == [op]
                && entry.workflow.attempts == 1
        }) {
            return Err(EvolutionError::InvalidReport);
        }
    }
    let champion = report
        .history
        .iter()
        .max_by(|a, b| rank(a, b))
        .ok_or(EvolutionError::InvalidReport)?;
    if champion.workflow != report.challenger {
        return Err(EvolutionError::InvalidReport);
    }

    let before = &report.validation_baseline;
    let after = &report.validation_challenger;
    // The upstream emits -1 when holdout evaluation fails; this is a valid
    // research report but must never be considered an improvement.
    let improved = before.iter().chain(after).all(|v| v[1] >= 0.0)
        && before
            .iter()
            .zip(after)
            .all(|(b, c)| c[0] >= b[0] && c[1] >= b[1])
        && after.iter().map(|v| v[0]).sum::<f64>()
            > before.iter().map(|v| v[0]).sum::<f64>() + 1e-12;
    if report.promoted != improved
        || (improved && report.selected.as_ref() != Some(&report.challenger))
        || (!improved && report.selected.is_some())
    {
        return Err(EvolutionError::InvalidReport);
    }
    Ok(improved)
}

#[derive(Debug, Serialize)]
pub struct ResearchReceipt {
    pub request: ResearchRequest,
    pub reference_commit: &'static str,
    pub report_sha256: String,
    pub benchmark_improved: bool,
    pub evidence_scope: &'static str,
    pub release_admission: &'static str,
}

#[derive(Debug)]
pub struct ResearchResult {
    pub receipt: ResearchReceipt,
    /// Preserve the exact bytes for later independent audit.
    pub report_bytes: Vec<u8>,
}

pub struct OmegaXResearchAdapter {
    interpreter: PathBuf,
    workdir: PathBuf,
    deadline: Duration,
}

async fn bounded_read<R: AsyncRead + Unpin>(reader: R, limit: usize) -> io::Result<Vec<u8>> {
    let mut bytes = Vec::new();
    reader.take((limit + 1) as u64).read_to_end(&mut bytes).await?;
    if bytes.len() > limit {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "OMEGA-X output limit"));
    }
    Ok(bytes)
}

impl OmegaXResearchAdapter {
    /// The operator must provision an independently verified, immutable venv
    /// containing the pinned engine revision, and an OS-level sandbox/quotas
    /// if required. Paths must never originate from an agent or request.
    pub fn new(
        interpreter: PathBuf, workdir: PathBuf, deadline: Duration,
    ) -> Result<Self, EvolutionError> {
        if !interpreter.is_absolute() || !interpreter.is_file()
            || !workdir.is_absolute() || !workdir.is_dir()
            || deadline < Duration::from_secs(1) || deadline > Duration::from_secs(300)
        {
            return Err(EvolutionError::Invalid);
        }
        Ok(Self { interpreter, workdir, deadline })
    }

    /// Executes only the upstream offline meta benchmark. The agent ID is
    /// correlation metadata, not an input to the upstream synthetic workload.
    /// No paid/provider flags, shell, fallback, tool grants or release calls.
    pub async fn run(
        &self, trusted_tenant: &str, request: ResearchRequest,
    ) -> Result<ResearchResult, EvolutionError> {
        validate_request(trusted_tenant, &request)?;
        let mut child = Command::new(&self.interpreter)
            .args(["-I", "-m", "omega_x_evolution.meta", "--rounds"])
            .arg(request.rounds.to_string())
            .arg("--population").arg(request.population.to_string())
            .arg("--generations").arg(request.generations.to_string())
            .arg("--seed").arg(request.seed.to_string())
            .env_clear().current_dir(&self.workdir)
            .stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped())
            .kill_on_drop(true).spawn()?;
        let stdout = child.stdout.take().ok_or(EvolutionError::EngineFailed)?;
        let stderr = child.stderr.take().ok_or(EvolutionError::EngineFailed)?;
        let result = timeout(self.deadline, async {
            tokio::try_join!(
                child.wait(),
                bounded_read(stdout, MAX_REPORT_BYTES),
                bounded_read(stderr, MAX_STDERR_BYTES)
            )
        }).await;
        let (status, bytes, _) = match result {
            Ok(Ok(v)) => v,
            failure => {
                let _ = child.start_kill();
                let _ = timeout(Duration::from_secs(1), child.wait()).await;
                return match failure {
                    Err(_) => Err(EvolutionError::Timeout),
                    Ok(Err(e)) => Err(EvolutionError::Io(e)),
                    Ok(Ok(_)) => unreachable!(),
                };
            }
        };
        if !status.success() {
            return Err(EvolutionError::EngineFailed);
        }
        let improved = validate_research_report(trusted_tenant, &request, &bytes)?;
        Ok(ResearchResult {
            receipt: ResearchReceipt {
                request,
                reference_commit: OMEGA_X_REFERENCE_COMMIT,
                report_sha256: format!("{:x}", Sha256::digest(&bytes)),
                benchmark_improved: improved,
                evidence_scope: "OFFLINE_SYNTHETIC_WORKFLOW_BENCHMARK_UNATTESTED",
                release_admission: "DENY",
            },
            report_bytes: bytes,
        })
    }
}
