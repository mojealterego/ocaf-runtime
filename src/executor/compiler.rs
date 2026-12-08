//! Fixed-task Android/Gradle compiler executor for Newdex.
//!
//! The executor accepts only an immutable, source-bound snapshot, stages it
//! using idempotent bounded chunks, and runs one allowlisted Gradle task in a
//! preloaded rootless Podman image. It never accepts a shell command, image,
//! path, Gradle flag, environment variable or executable from an RPC caller.
use std::collections::{BTreeMap, HashMap};
use std::fs::{self, OpenOptions};
use std::io::{self, Write};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Component, Path, PathBuf};
use std::process::Stdio;
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use base64::engine::general_purpose::STANDARD as B64;
use base64::Engine as _;
use hmac::{Hmac, Mac};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use tokio::io::{AsyncRead, AsyncReadExt};
use tokio::process::Command;
use tokio::sync::Mutex;
use tokio::time::timeout;
use uuid::Uuid;

use crate::executor::{ExecutionContext, ToolError, ToolExecutor};
use crate::registry::ToolManifest;

type HmacSha256 = Hmac<Sha256>;

const SOURCE_DOMAIN: &[u8] = b"NEWGPT-NEWDEX-SOURCE-TREE-V1\0";
const RECEIPT_DOMAIN: &[u8] = b"OCAF-NEWDEX-COMPILER-RECEIPT-V1\0";
const MAX_TASKS: usize = 4;
const MAX_FILES: usize = 2_000;
const MAX_FILE_BYTES: usize = 512 * 1024;
const MAX_TOTAL_BYTES: u64 = 40 * 1024 * 1024;
const MAX_CHUNK_BYTES: usize = 12 * 1024;
const MAX_PATH_BYTES: usize = 2_048;
const MAX_STAGE_AGE: Duration = Duration::from_secs(30 * 60);
const MAX_OUTPUT_BYTES: usize = 512 * 1024;
const MAX_JUNIT_FILE_BYTES: usize = 2 * 1024 * 1024;
const MAX_JUNIT_TOTAL_BYTES: usize = 8 * 1024 * 1024;
const MAX_TESTS: u32 = 200_000;
const VERIFY_TIMEOUT: Duration = Duration::from_secs(15 * 60);
const GRADLE_TASK: &str = "android.testDebugUnitTest";
const GRADLE_ENTRYPOINT: &str = "/opt/gradle/bin/gradle";
const GRADLE_ARGS: &[&str] = &[
    "--no-daemon",
    "--offline",
    "--no-build-cache",
    "--max-workers=2",
    "--console=plain",
    "testDebugUnitTest",
];

pub struct CompilerConfig {
    pub tenant_id: String,
    pub agent_id: String,
    pub authenticated_principal: String,
    pub toolchain_image: String,
    pub toolchain_sha256: String,
    pub podman_path: PathBuf,
    pub podman_sha256: String,
    pub staging_root: PathBuf,
    pub(crate) receipt_key: [u8; 32],
}

impl std::fmt::Debug for CompilerConfig {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.debug_struct("CompilerConfig")
            .field("tenant_id", &self.tenant_id)
            .field("agent_id", &self.agent_id)
            .field("authenticated_principal", &self.authenticated_principal)
            .field("toolchain_image", &self.toolchain_image)
            .field("toolchain_sha256", &self.toolchain_sha256)
            .field("podman_path", &self.podman_path)
            .field("podman_sha256", &self.podman_sha256)
            .field("staging_root", &self.staging_root)
            .field("receipt_key", &"[REDACTED]")
            .finish()
    }
}

impl Drop for CompilerConfig {
    fn drop(&mut self) {
        self.receipt_key.fill(0);
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct VerificationRequest {
    schema_version: u8,
    task_id: String,
    task_name: String,
    source_commit_sha: String,
    source_tree_sha256: String,
    source_file_count: u32,
    source_total_bytes: u64,
}

impl VerificationRequest {
    fn validate(&self) -> Result<(), ToolError> {
        if self.schema_version != 1
            || Uuid::parse_str(&self.task_id)
                .map(|uuid| uuid.to_string() != self.task_id)
                .unwrap_or(true)
            || self.task_name != GRADLE_TASK
            || !valid_commit_sha(&self.source_commit_sha)
            || !valid_sha256(&self.source_tree_sha256)
            || self.source_file_count as usize > MAX_FILES
            || self.source_total_bytes > MAX_TOTAL_BYTES
        {
            return Err(ToolError::Validation(
                "compiler request does not match the fixed source-bound contract".into(),
            ));
        }
        Ok(())
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct BeginFileRequest {
    schema_version: u8,
    task_id: String,
    path: String,
    mode_bits: u32,
    size_bytes: u64,
    content_sha256: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct ChunkRequest {
    schema_version: u8,
    task_id: String,
    path: String,
    offset: u64,
    chunk_sha256: String,
    content_base64: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct FinishFileRequest {
    schema_version: u8,
    task_id: String,
    path: String,
    content_sha256: String,
    size_bytes: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct FinishStageRequest {
    schema_version: u8,
    task_id: String,
    source_commit_sha: String,
    source_tree_sha256: String,
    source_file_count: u32,
    source_total_bytes: u64,
}

#[derive(Debug, Clone)]
struct StagedFile {
    mode_bits: u32,
    size_bytes: u64,
    content_sha256: String,
    bytes: Vec<u8>,
    complete: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum StageStatus {
    Uploading,
    Ready,
    Running,
    Complete,
}

#[derive(Debug, Clone)]
struct Stage {
    owner: String,
    request: VerificationRequest,
    files: BTreeMap<String, StagedFile>,
    status: StageStatus,
    created: Instant,
    signed_receipt: Option<Value>,
}

#[derive(Default)]
struct StageStore {
    stages: HashMap<String, Stage>,
}

#[derive(Clone, Copy)]
pub enum CompilerOperation {
    Begin,
    File,
    Chunk,
    FileFinish,
    Finish,
    Verify,
}

impl CompilerOperation {
    #[cfg(test)]
    fn from_tool_name(name: &str) -> Option<Self> {
        match name {
            "compiler.stage.begin" => Some(Self::Begin),
            "compiler.stage.file" => Some(Self::File),
            "compiler.stage.chunk" => Some(Self::Chunk),
            "compiler.stage.file.finish" => Some(Self::FileFinish),
            "compiler.stage.finish" => Some(Self::Finish),
            "compiler.verify" => Some(Self::Verify),
            _ => None,
        }
    }

    fn tool_name(self) -> &'static str {
        match self {
            Self::Begin => "compiler.stage.begin",
            Self::File => "compiler.stage.file",
            Self::Chunk => "compiler.stage.chunk",
            Self::FileFinish => "compiler.stage.file.finish",
            Self::Finish => "compiler.stage.finish",
            Self::Verify => "compiler.verify",
        }
    }
}

#[derive(Clone)]
pub struct CompilerToolExecutor {
    service: Arc<CompilerService>,
    operation: CompilerOperation,
}

impl CompilerToolExecutor {
    pub fn new(service: Arc<CompilerService>, operation: CompilerOperation) -> Self {
        Self { service, operation }
    }

    pub fn manifest(operation: CompilerOperation) -> ToolManifest {
        let (input_schema, timeout_ms) = match operation {
            CompilerOperation::Begin => (begin_schema(), 30_000),
            CompilerOperation::File => (file_schema(), 30_000),
            CompilerOperation::Chunk => (chunk_schema(), 30_000),
            CompilerOperation::FileFinish => (finish_file_schema(), 30_000),
            CompilerOperation::Finish => (finish_stage_schema(), 30_000),
            CompilerOperation::Verify => (begin_schema(), VERIFY_TIMEOUT.as_millis() as u64),
        };
        ToolManifest {
            name: operation.tool_name().to_owned(),
            description: format!("Newdex fixed compiler staging operation: {}", operation.tool_name()),
            input_schema,
            output_schema: json!({"type":"string","maxLength":16384}),
            cost_sats: 0,
            permissions: Vec::new(),
            timeout_ms,
            enabled: true,
        }
    }
}

#[async_trait::async_trait]
impl ToolExecutor for CompilerToolExecutor {
    async fn execute(&self, args: Value, ctx: &ExecutionContext) -> Result<Value, ToolError> {
        self.service
            .execute(self.operation, args, ctx)
            .await
            .map(Value::String)
    }
}

pub struct CompilerService {
    config: CompilerConfig,
    runner: PodmanRunner,
    store: Mutex<StageStore>,
}

impl CompilerService {
    pub async fn from_config(config: CompilerConfig) -> Result<Arc<Self>, ToolError> {
        validate_compiler_config(&config)?;
        let runner = PodmanRunner::preflight(&config).await?;
        Ok(Arc::new(Self {
            config,
            runner,
            store: Mutex::new(StageStore::default()),
        }))
    }

    async fn execute(
        &self,
        operation: CompilerOperation,
        args: Value,
        ctx: &ExecutionContext,
    ) -> Result<String, ToolError> {
        if ctx.agent_id != self.config.authenticated_principal {
            return Err(ToolError::Validation("compiler peer identity is not allowlisted".into()));
        }
        match operation {
            CompilerOperation::Begin => self.begin(args, ctx).await,
            CompilerOperation::File => self.file(args, ctx).await,
            CompilerOperation::Chunk => self.chunk(args, ctx).await,
            CompilerOperation::FileFinish => self.file_finish(args, ctx).await,
            CompilerOperation::Finish => self.finish(args, ctx).await,
            CompilerOperation::Verify => self.verify(args, ctx).await,
        }
    }

    async fn begin(&self, args: Value, ctx: &ExecutionContext) -> Result<String, ToolError> {
        let request: VerificationRequest = decode_strict(args)?;
        request.validate()?;
        let mut store = self.store.lock().await;
        expire_stages(&mut store);
        if let Some(existing) = store.stages.get(&request.task_id) {
            if existing.owner != ctx.agent_id || existing.request != request {
                return Err(ToolError::Validation("task ID was reused with a different peer or source identity".into()));
            }
            return Ok(json!({
                "accepted": true,
                "task_id": request.task_id,
                "source_tree_sha256": request.source_tree_sha256
            }).to_string());
        }
        if store.stages.len() >= MAX_TASKS {
            return Err(ToolError::Execution("compiler staging capacity is exhausted".into()));
        }
        store.stages.insert(
            request.task_id.clone(),
            Stage {
                owner: ctx.agent_id.clone(),
                request: request.clone(),
                files: BTreeMap::new(),
                status: StageStatus::Uploading,
                created: Instant::now(),
                signed_receipt: None,
            },
        );
        Ok(json!({
            "accepted": true,
            "task_id": request.task_id,
            "source_tree_sha256": request.source_tree_sha256
        }).to_string())
    }

    async fn file(&self, args: Value, ctx: &ExecutionContext) -> Result<String, ToolError> {
        let input: BeginFileRequest = decode_strict(args)?;
        if input.schema_version != 1
            || !safe_source_path(&input.path)
            || !matches!(input.mode_bits, 33188 | 33261)
            || input.size_bytes > MAX_FILE_BYTES as u64
            || !valid_sha256(&input.content_sha256)
        {
            return Err(ToolError::Validation("compiler source file metadata is invalid".into()));
        }
        let mut store = self.store.lock().await;
        let stage = owned_stage_mut(&mut store, &input.task_id, &ctx.agent_id)?;
        if stage.status == StageStatus::Running {
            return Err(ToolError::Execution("compiler task is already running".into()));
        }
        if stage.status == StageStatus::Complete {
            let existing = stage.files.get(&input.path).ok_or_else(|| ToolError::Validation("completed stage has no requested file".into()))?;
            if existing.mode_bits != input.mode_bits
                || existing.size_bytes != input.size_bytes
                || existing.content_sha256 != input.content_sha256
            {
                return Err(ToolError::Validation("completed source file metadata cannot change".into()));
            }
            return file_ack(&input, existing.bytes.len());
        }
        if let Some(existing) = stage.files.get(&input.path) {
            if existing.mode_bits != input.mode_bits
                || existing.size_bytes != input.size_bytes
                || existing.content_sha256 != input.content_sha256
            {
                return Err(ToolError::Validation("source path metadata conflicts with the original stage".into()));
            }
            return file_ack(&input, existing.bytes.len());
        }
        if stage.status != StageStatus::Uploading {
            return Err(ToolError::Validation("a finalized source stage cannot be extended".into()));
        }
        if stage.files.len() >= MAX_FILES {
            return Err(ToolError::Validation("compiler stage exceeds the 2,000-file limit".into()));
        }
        let declared = stage.files.values().try_fold(input.size_bytes, |total, file| {
            total.checked_add(file.size_bytes).ok_or_else(|| ToolError::Validation("source byte count overflow".into()))
        })?;
        if declared > stage.request.source_total_bytes || declared > MAX_TOTAL_BYTES {
            return Err(ToolError::Validation("declared source files exceed the request byte budget".into()));
        }
        stage.files.insert(
            input.path.clone(),
            StagedFile {
                mode_bits: input.mode_bits,
                size_bytes: input.size_bytes,
                content_sha256: input.content_sha256.clone(),
                bytes: Vec::with_capacity(input.size_bytes as usize),
                complete: false,
            },
        );
        file_ack(&input, 0)
    }

    async fn chunk(&self, args: Value, ctx: &ExecutionContext) -> Result<String, ToolError> {
        let input: ChunkRequest = decode_strict(args)?;
        if input.schema_version != 1
            || !safe_source_path(&input.path)
            || !valid_sha256(&input.chunk_sha256)
            || input.content_base64.len() > (MAX_CHUNK_BYTES * 4 / 3 + 8)
        {
            return Err(ToolError::Validation("compiler source chunk metadata is invalid".into()));
        }
        let chunk = B64.decode(input.content_base64.as_bytes())
            .map_err(|_| ToolError::Validation("compiler source chunk is not valid Base64".into()))?;
        if chunk.is_empty() || chunk.len() > MAX_CHUNK_BYTES || sha256_hex(&chunk) != input.chunk_sha256 {
            return Err(ToolError::Validation("compiler source chunk length or digest mismatch".into()));
        }
        let mut store = self.store.lock().await;
        let stage = owned_stage_mut(&mut store, &input.task_id, &ctx.agent_id)?;
        if stage.status != StageStatus::Uploading {
            return Err(ToolError::Validation("compiler source stage is not accepting chunks".into()));
        }
        let file = stage.files.get_mut(&input.path)
            .ok_or_else(|| ToolError::Validation("compiler source file was not opened".into()))?;
        if file.complete {
            return Err(ToolError::Validation("compiler source file is already complete".into()));
        }
        let current = file.bytes.len() as u64;
        let end = input.offset.checked_add(chunk.len() as u64)
            .ok_or_else(|| ToolError::Validation("compiler source chunk offset overflow".into()))?;
        if end > file.size_bytes {
            return Err(ToolError::Validation("compiler source chunk exceeds file size".into()));
        }
        if input.offset < current {
            let start = input.offset as usize;
            let finish = end as usize;
            if finish > file.bytes.len() || file.bytes.get(start..finish) != Some(chunk.as_slice()) {
                return Err(ToolError::Validation("compiler source chunk conflicts with bytes already staged".into()));
            }
        } else if input.offset == current {
            file.bytes.extend_from_slice(&chunk);
        } else {
            return Err(ToolError::Validation("compiler source chunk has a gap".into()));
        }
        Ok(json!({
            "task_id": input.task_id,
            "path": input.path,
            "next_offset": file.bytes.len()
        }).to_string())
    }

    async fn file_finish(&self, args: Value, ctx: &ExecutionContext) -> Result<String, ToolError> {
        let input: FinishFileRequest = decode_strict(args)?;
        if input.schema_version != 1 || !safe_source_path(&input.path) || !valid_sha256(&input.content_sha256) {
            return Err(ToolError::Validation("compiler source completion metadata is invalid".into()));
        }
        let mut store = self.store.lock().await;
        let stage = owned_stage_mut(&mut store, &input.task_id, &ctx.agent_id)?;
        if stage.status == StageStatus::Complete {
            let file = stage.files.get(&input.path).ok_or_else(|| ToolError::Validation("completed stage is missing a source file".into()))?;
            if file.content_sha256 != input.content_sha256 || file.size_bytes != input.size_bytes || !file.complete {
                return Err(ToolError::Validation("completed source file metadata mismatch".into()));
            }
            return file_finish_ack(&input);
        }
        if stage.status != StageStatus::Uploading {
            return Err(ToolError::Validation("compiler source stage is not accepting file completion".into()));
        }
        let file = stage.files.get_mut(&input.path)
            .ok_or_else(|| ToolError::Validation("compiler source file was not opened".into()))?;
        if file.size_bytes != input.size_bytes || file.content_sha256 != input.content_sha256 {
            return Err(ToolError::Validation("compiler source completion does not match declared metadata".into()));
        }
        if file.bytes.len() as u64 != file.size_bytes || sha256_hex(&file.bytes) != file.content_sha256 {
            return Err(ToolError::Validation("compiler source file size or SHA-256 mismatch".into()));
        }
        file.complete = true;
        file_finish_ack(&input)
    }

    async fn finish(&self, args: Value, ctx: &ExecutionContext) -> Result<String, ToolError> {
        let input: FinishStageRequest = decode_strict(args)?;
        if input.schema_version != 1
            || !valid_commit_sha(&input.source_commit_sha)
            || !valid_sha256(&input.source_tree_sha256)
        {
            return Err(ToolError::Validation("compiler source stage identity is invalid".into()));
        }
        let mut store = self.store.lock().await;
        let stage = owned_stage_mut(&mut store, &input.task_id, &ctx.agent_id)?;
        if input.source_commit_sha != stage.request.source_commit_sha
            || input.source_tree_sha256 != stage.request.source_tree_sha256
            || input.source_file_count != stage.request.source_file_count
            || input.source_total_bytes != stage.request.source_total_bytes
        {
            return Err(ToolError::Validation("compiler stage identity differs from begin request".into()));
        }
        if stage.status == StageStatus::Ready || stage.status == StageStatus::Running || stage.status == StageStatus::Complete {
            return stage_finish_ack(&stage.request);
        }
        if stage.files.len() != stage.request.source_file_count as usize
            || stage.files.values().any(|file| !file.complete)
        {
            return Err(ToolError::Validation("compiler source stage is incomplete".into()));
        }
        let total = stage.files.values().try_fold(0u64, |sum, file| {
            sum.checked_add(file.size_bytes).ok_or_else(|| ToolError::Validation("compiler source total overflow".into()))
        })?;
        if total != stage.request.source_total_bytes {
            return Err(ToolError::Validation("compiler source total byte count mismatch".into()));
        }
        if source_tree_digest(&stage.files)? != stage.request.source_tree_sha256 {
            return Err(ToolError::Validation("compiler source tree digest does not match the committed snapshot".into()));
        }
        stage.status = StageStatus::Ready;
        stage_finish_ack(&stage.request)
    }

    async fn verify(&self, args: Value, ctx: &ExecutionContext) -> Result<String, ToolError> {
        let request: VerificationRequest = decode_strict(args)?;
        request.validate()?;
        let staged = {
            let mut store = self.store.lock().await;
            let stage = owned_stage_mut(&mut store, &request.task_id, &ctx.agent_id)?;
            if stage.request != request {
                return Err(ToolError::Validation("compiler verification request differs from staged source".into()));
            }
            if stage.status == StageStatus::Complete {
                let receipt = stage.signed_receipt.clone()
                    .ok_or_else(|| ToolError::Execution("completed compiler stage is missing its receipt".into()))?;
                return Ok(receipt.to_string());
            }
            if stage.status == StageStatus::Running {
                return Err(ToolError::Execution("compiler verification is already running; result is uncertain".into()));
            }
            if stage.status != StageStatus::Ready {
                return Err(ToolError::Validation("compiler source stage must be complete before verification".into()));
            }
            stage.status = StageStatus::Running;
            stage.clone()
        };

        let run_result = self.runner.run(&self.config, &request, &staged).await;
        let (receipt, signed) = match run_result {
            Ok(value) => value,
            Err(error) => {
                let mut store = self.store.lock().await;
                if let Some(stage) = store.stages.get_mut(&request.task_id) {
                    if stage.owner == ctx.agent_id {
                        stage.status = StageStatus::Ready;
                    }
                }
                return Err(error);
            }
        };
        let signed_value = serde_json::to_value(&signed)
            .map_err(|_| ToolError::Execution("cannot serialize compiler receipt".into()))?;
        let mut store = self.store.lock().await;
        let stage = owned_stage_mut(&mut store, &request.task_id, &ctx.agent_id)?;
        stage.status = StageStatus::Complete;
        stage.signed_receipt = Some(signed_value.clone());
        let _ = receipt;
        Ok(signed_value.to_string())
    }
}

fn owned_stage_mut<'a>(
    store: &'a mut StageStore,
    task_id: &str,
    owner: &str,
) -> Result<&'a mut Stage, ToolError> {
    let stage = store.stages.get_mut(task_id)
        .ok_or_else(|| ToolError::Validation("compiler stage was not initialized".into()))?;
    if stage.owner != owner {
        return Err(ToolError::Validation("compiler stage belongs to another authenticated peer".into()));
    }
    Ok(stage)
}

fn expire_stages(store: &mut StageStore) {
    store.stages.retain(|_, stage| stage.created.elapsed() <= MAX_STAGE_AGE || stage.status == StageStatus::Running);
}

fn file_ack(input: &BeginFileRequest, next_offset: usize) -> Result<String, ToolError> {
    Ok(json!({
        "accepted": true,
        "task_id": input.task_id,
        "path": input.path,
        "next_offset": next_offset
    }).to_string())
}

fn file_finish_ack(input: &FinishFileRequest) -> Result<String, ToolError> {
    Ok(json!({
        "complete": true,
        "task_id": input.task_id,
        "path": input.path,
        "content_sha256": input.content_sha256
    }).to_string())
}

fn stage_finish_ack(input: &VerificationRequest) -> Result<String, ToolError> {
    Ok(json!({
        "complete": true,
        "task_id": input.task_id,
        "source_tree_sha256": input.source_tree_sha256,
        "source_file_count": input.source_file_count,
        "source_total_bytes": input.source_total_bytes
    }).to_string())
}

fn decode_strict<T: for<'de> Deserialize<'de>>(value: Value) -> Result<T, ToolError> {
    serde_json::from_value(value)
        .map_err(|_| ToolError::Validation("compiler operation payload is malformed or contains unknown fields".into()))
}

fn valid_sha256(value: &str) -> bool {
    value.len() == 64 && value.bytes().all(|byte| byte.is_ascii_hexdigit() && !byte.is_ascii_uppercase())
}

fn valid_commit_sha(value: &str) -> bool {
    matches!(value.len(), 40 | 64) && value.bytes().all(|byte| byte.is_ascii_hexdigit() && !byte.is_ascii_uppercase())
}

fn safe_source_path(path: &str) -> bool {
    if path.is_empty()
        || path.len() > MAX_PATH_BYTES
        || path.starts_with('/')
        || path.contains('\\')
        || path.chars().any(|character| character.is_control() || character == ':')
    {
        return false;
    }
    let segments: Vec<&str> = path.split('/').collect();
    if segments.iter().any(|segment| {
        segment.is_empty() || *segment == "." || *segment == ".." || segment.chars().count() > 128
    }) {
        return false;
    }
    let sensitive_names = [
        ".env", ".netrc", ".npmrc", ".pypirc", ".git-credentials",
        "credentials", "credentials.json", "secrets", "secrets.json",
        "id_rsa", "id_ed25519", "private.key",
    ];
    let sensitive_extensions = [
        ".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".token", ".credentials",
    ];
    for segment in &segments {
        let lower = segment.to_ascii_lowercase();
        if lower == ".git"
            || lower == ".gradle"
            || lower == ".newdex-private"
            || lower == ".env"
            || (lower.starts_with(".env.") && lower != ".env.example")
            || sensitive_names.contains(&lower.as_str())
            || sensitive_extensions.iter().any(|suffix| lower.ends_with(suffix))
            || lower.starts_with(".newdex-recovery")
            || lower.contains(".newdex-tmp-")
            || lower.contains(".newdex-backup-")
        {
            return false;
        }
    }
    true
}

fn source_tree_digest(files: &BTreeMap<String, StagedFile>) -> Result<String, ToolError> {
    let mut digest = Sha256::new();
    digest.update(SOURCE_DOMAIN);
    digest.update((files.len() as u32).to_be_bytes());
    for (path, file) in files {
        if !safe_source_path(path) || !matches!(file.mode_bits, 33188 | 33261) || !valid_sha256(&file.content_sha256) {
            return Err(ToolError::Validation("compiler source tree contains invalid metadata".into()));
        }
        let path_bytes = path.as_bytes();
        digest.update((path_bytes.len() as u32).to_be_bytes());
        digest.update(path_bytes);
        digest.update(file.mode_bits.to_be_bytes());
        digest.update(file.size_bytes.to_be_bytes());
        let raw_hash = decode_sha256(&file.content_sha256)?;
        digest.update(raw_hash);
    }
    Ok(hex_lower(&digest.finalize()))
}

fn decode_sha256(value: &str) -> Result<[u8; 32], ToolError> {
    if !valid_sha256(value) {
        return Err(ToolError::Validation("invalid SHA-256 encoding".into()));
    }
    let mut output = [0u8; 32];
    for (index, byte) in output.iter_mut().enumerate() {
        let offset = index * 2;
        *byte = u8::from_str_radix(&value[offset..offset + 2], 16)
            .map_err(|_| ToolError::Validation("invalid SHA-256 encoding".into()))?;
    }
    Ok(output)
}

fn hex_lower(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        out.push(HEX[(byte >> 4) as usize] as char);
        out.push(HEX[(byte & 0x0f) as usize] as char);
    }
    out
}

fn sha256_hex(bytes: &[u8]) -> String {
    hex_lower(&Sha256::digest(bytes))
}

#[derive(Debug, Clone, Serialize)]
struct CompilerReceipt {
    schema_version: u8,
    tenant_id: String,
    agent_id: String,
    task_id: String,
    task_name: String,
    source_commit_sha: String,
    source_tree_sha256: String,
    source_file_count: u32,
    source_total_bytes: u64,
    toolchain_image_sha256: String,
    exit_code: i32,
    tests_run: u32,
    tests_failed: u32,
    tests_errors: u32,
    tests_skipped: u32,
    output_sha256: String,
    elapsed_ms: u64,
    completed_unix_secs: u64,
}

impl CompilerReceipt {
    fn canonical_payload(&self) -> Result<Vec<u8>, ToolError> {
        let mut output = Vec::with_capacity(1024);
        output.extend_from_slice(RECEIPT_DOMAIN);
        output.push(self.schema_version);
        write_string(&mut output, &self.tenant_id)?;
        write_string(&mut output, &self.agent_id)?;
        write_string(&mut output, &self.task_id)?;
        write_string(&mut output, &self.task_name)?;
        write_string(&mut output, &self.source_commit_sha)?;
        write_string(&mut output, &self.source_tree_sha256)?;
        output.extend_from_slice(&self.source_file_count.to_be_bytes());
        output.extend_from_slice(&self.source_total_bytes.to_be_bytes());
        write_string(&mut output, &self.toolchain_image_sha256)?;
        output.extend_from_slice(&self.exit_code.to_be_bytes());
        output.extend_from_slice(&self.tests_run.to_be_bytes());
        output.extend_from_slice(&self.tests_failed.to_be_bytes());
        output.extend_from_slice(&self.tests_errors.to_be_bytes());
        output.extend_from_slice(&self.tests_skipped.to_be_bytes());
        write_string(&mut output, &self.output_sha256)?;
        output.extend_from_slice(&self.elapsed_ms.to_be_bytes());
        output.extend_from_slice(&self.completed_unix_secs.to_be_bytes());
        Ok(output)
    }
}

#[derive(Debug, Serialize)]
struct SignedReceipt {
    receipt: CompilerReceipt,
    hmac_sha256_hex: String,
}

fn write_string(output: &mut Vec<u8>, value: &str) -> Result<(), ToolError> {
    let bytes = value.as_bytes();
    if bytes.len() > u32::MAX as usize {
        return Err(ToolError::Validation("compiler receipt string is too long".into()));
    }
    output.extend_from_slice(&(bytes.len() as u32).to_be_bytes());
    output.extend_from_slice(bytes);
    Ok(())
}

#[derive(Clone)]
pub struct PodmanRunner {
    podman_path: PathBuf,
    toolchain_image: String,
    toolchain_sha256: String,
    staging_root: PathBuf,
}

impl PodmanRunner {
    pub async fn preflight(config: &CompilerConfig) -> Result<Self, ToolError> {
        verify_pinned_podman(&config.podman_path, &config.podman_sha256)?;
        verify_rootless_podman(&config.podman_path).await?;
        ensure_local_toolchain(&config.podman_path, &config.toolchain_image).await?;
        ensure_staging_root(&config.staging_root)?;
        Ok(Self {
            podman_path: config.podman_path.clone(),
            toolchain_image: config.toolchain_image.clone(),
            toolchain_sha256: config.toolchain_sha256.clone(),
            staging_root: config.staging_root.clone(),
        })
    }

    async fn run(
        &self,
        config: &CompilerConfig,
        request: &VerificationRequest,
        stage: &Stage,
    ) -> Result<(CompilerReceipt, SignedReceipt), ToolError> {
        let workspace = self.staging_root.join(&request.task_id);
        if workspace.exists() || fs::symlink_metadata(&workspace).is_ok() {
            return Err(ToolError::Execution("compiler workspace residue already exists; operator cleanup required".into()));
        }
        fs::create_dir(&workspace).map_err(|_| ToolError::Execution("cannot create private compiler workspace".into()))?;
        fs::set_permissions(&workspace, fs::Permissions::from_mode(0o700))
            .map_err(|_| ToolError::Execution("cannot seal private compiler workspace".into()))?;
        let result = self.run_in_workspace(config, request, stage, &workspace).await;
        if let Err(cleanup) = remove_private_workspace(&self.staging_root, &workspace) {
            tracing::error!(error=%cleanup, "compiler workspace cleanup failed closed");
            return Err(ToolError::Execution("compiler workspace cleanup failed".into()));
        }
        result
    }

    async fn run_in_workspace(
        &self,
        config: &CompilerConfig,
        request: &VerificationRequest,
        stage: &Stage,
        workspace: &Path,
    ) -> Result<(CompilerReceipt, SignedReceipt), ToolError> {
        for (relative, file) in &stage.files {
            if !file.complete || file.bytes.len() as u64 != file.size_bytes {
                return Err(ToolError::Validation("compiler source snapshot is incomplete".into()));
            }
            write_private_file(workspace, relative, file)?;
        }

        let cid_file = self.staging_root.join(format!("{}.cid", request.task_id));
        if fs::symlink_metadata(&cid_file).is_ok() {
            return Err(ToolError::Execution("compiler container-id residue already exists".into()));
        }
        let _cid_cleanup = PrivateCidFile(cid_file.clone());
        let started = Instant::now();
        let mut command = Command::new(&self.podman_path);
        command
            .arg("run")
            .arg("--rm")
            .arg("--pull=never")
            .arg("--network=none")
            .arg("--read-only")
            .arg("--cap-drop=ALL")
            .arg("--security-opt=no-new-privileges")
            .arg("--pids-limit=128")
            .arg("--memory=3g")
            .arg("--cpus=2")
            .arg("--userns=keep-id")
            .arg("--log-driver=none")
            .arg("--cidfile")
            .arg(&cid_file)
            .arg("--volume")
            .arg(format!("{}:/workspace:rw", workspace.display()))
            .arg("--tmpfs")
            .arg("/tmp:rw,noexec,nosuid,nodev,size=256m")
            .arg("--env")
            .arg("HOME=/tmp/home")
            .arg("--workdir")
            .arg("/workspace")
            .arg("--entrypoint")
            .arg(GRADLE_ENTRYPOINT)
            .arg(&self.toolchain_image);
        for argument in GRADLE_ARGS {
            command.arg(argument);
        }
        command
            .env_clear()
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .kill_on_drop(true);

        let mut child = command.spawn()
            .map_err(|_| ToolError::Execution("cannot start pinned rootless Podman".into()))?;
        let stdout = child.stdout.take().ok_or_else(|| ToolError::Execution("compiler stdout unavailable".into()))?;
        let stderr = child.stderr.take().ok_or_else(|| ToolError::Execution("compiler stderr unavailable".into()))?;
        let stdout_task = tokio::spawn(capture_limited(stdout, MAX_OUTPUT_BYTES));
        let stderr_task = tokio::spawn(capture_limited(stderr, MAX_OUTPUT_BYTES));

        let status = match timeout(VERIFY_TIMEOUT, child.wait()).await {
            Ok(result) => result.map_err(|_| ToolError::Execution("cannot collect compiler process exit status".into()))?,
            Err(_) => {
                let _ = child.kill().await;
                let _ = child.wait().await;
                self.stop_container_from_cid_file(&cid_file).await;
                let _ = stdout_task.await;
                let _ = stderr_task.await;
                return Err(ToolError::Timeout);
            }
        };
        let stdout_capture = stdout_task.await
            .map_err(|_| ToolError::Execution("compiler stdout collector failed".into()))?
            .map_err(|_| ToolError::Execution("compiler stdout capture failed".into()))?;
        let stderr_capture = stderr_task.await
            .map_err(|_| ToolError::Execution("compiler stderr collector failed".into()))?
            .map_err(|_| ToolError::Execution("compiler stderr capture failed".into()))?;
        if stdout_capture.truncated || stderr_capture.truncated {
            return Err(ToolError::Execution("compiler output exceeded the 512 KiB limit".into()));
        }

        let (tests_run, tests_failed, tests_errors, tests_skipped, junit_bytes) =
            collect_junit_counts(workspace).map_err(|_| ToolError::Execution("compiler JUnit evidence is missing or invalid".into()))?;
        let elapsed_ms = started.elapsed().as_millis().min(u64::MAX as u128) as u64;
        let completed_unix_secs = SystemTime::now().duration_since(UNIX_EPOCH)
            .map_err(|_| ToolError::Execution("compiler system clock is invalid".into()))?
            .as_secs();
        let exit_code = status.code().unwrap_or(125);
        let mut output_material = Vec::new();
        output_material.extend_from_slice(&stdout_capture.bytes);
        output_material.push(0);
        output_material.extend_from_slice(&stderr_capture.bytes);
        output_material.push(0);
        output_material.extend_from_slice(&junit_bytes);
        let receipt = CompilerReceipt {
            schema_version: 1,
            tenant_id: config.tenant_id.clone(),
            agent_id: ctx_agent_id(stage, request, &config.agent_id),
            task_id: request.task_id.clone(),
            task_name: request.task_name.clone(),
            source_commit_sha: request.source_commit_sha.clone(),
            source_tree_sha256: request.source_tree_sha256.clone(),
            source_file_count: request.source_file_count,
            source_total_bytes: request.source_total_bytes,
            toolchain_image_sha256: self.toolchain_sha256.clone(),
            exit_code,
            tests_run,
            tests_failed,
            tests_errors,
            tests_skipped,
            output_sha256: sha256_hex(&output_material),
            elapsed_ms,
            completed_unix_secs,
        };
        let payload = receipt.canonical_payload()?;
        let mut mac = HmacSha256::new_from_slice(&config.receipt_key)
            .map_err(|_| ToolError::Execution("compiler receipt signing key is invalid".into()))?;
        mac.update(&payload);
        let signed = SignedReceipt {
            receipt,
            hmac_sha256_hex: hex_lower(&mac.finalize().into_bytes()),
        };
        let _ = fs::remove_file(&cid_file);
        Ok((signed.receipt.clone(), signed))
    }

    async fn stop_container_from_cid_file(&self, cid_file: &Path) {
        let Ok(value) = fs::read_to_string(cid_file) else { return; };
        let container_id = value.trim();
        if !(12..=64).contains(&container_id.len())
            || !container_id.bytes().all(|byte| byte.is_ascii_hexdigit() && !byte.is_ascii_uppercase())
        {
            return;
        }
        let _ = Command::new(&self.podman_path)
            .args(["kill", "--time", "0", container_id])
            .env_clear()
            .output()
            .await;
        let _ = Command::new(&self.podman_path)
            .args(["rm", "-f", container_id])
            .env_clear()
            .output()
            .await;
        let _ = fs::remove_file(cid_file);
    }
}

struct PrivateCidFile(PathBuf);

impl Drop for PrivateCidFile {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.0);
    }
}

struct CapturedOutput {
    bytes: Vec<u8>,
    truncated: bool,
}

async fn capture_limited<R: AsyncRead + Unpin>(mut reader: R, limit: usize) -> io::Result<CapturedOutput> {
    let mut stored = Vec::with_capacity(limit.min(64 * 1024));
    let mut buffer = [0u8; 8 * 1024];
    let mut truncated = false;
    loop {
        let read = reader.read(&mut buffer).await?;
        if read == 0 { break; }
        let available = limit.saturating_sub(stored.len());
        let keep = available.min(read);
        stored.extend_from_slice(&buffer[..keep]);
        if keep < read { truncated = true; }
    }
    Ok(CapturedOutput { bytes: stored, truncated })
}

async fn verify_rootless_podman(path: &Path) -> Result<(), ToolError> {
    let output = timeout(Duration::from_secs(10), Command::new(path)
        .args(["info", "--format", "{{.Host.Security.Rootless}}"])
        .env_clear()
        .output())
        .await
        .map_err(|_| ToolError::Execution("rootless Podman preflight timed out".into()))?
        .map_err(|_| ToolError::Execution("rootless Podman preflight failed".into()))?;
    if !output.status.success() || output.stdout.len() > 64 || String::from_utf8_lossy(&output.stdout).trim() != "true" {
        return Err(ToolError::Execution("compiler runtime requires rootless Podman".into()));
    }
    Ok(())
}

async fn ensure_local_toolchain(path: &Path, image: &str) -> Result<(), ToolError> {
    let output = timeout(Duration::from_secs(15), Command::new(path)
        .args(["image", "exists", image])
        .env_clear()
        .output())
        .await
        .map_err(|_| ToolError::Execution("pinned compiler toolchain image lookup timed out".into()))?
        .map_err(|_| ToolError::Execution("pinned compiler toolchain image lookup failed".into()))?;
    if !output.status.success() {
        return Err(ToolError::Execution("pinned compiler toolchain image is not preloaded locally".into()));
    }
    Ok(())
}

fn verify_pinned_podman(path: &Path, expected_sha: &str) -> Result<(), ToolError> {
    if !path.is_absolute() || !valid_sha256(expected_sha) {
        return Err(ToolError::Validation("Podman path or digest is invalid".into()));
    }
    let metadata = fs::symlink_metadata(path)
        .map_err(|_| ToolError::Validation("Podman executable is unavailable".into()))?;
    if !metadata.file_type().is_file()
        || metadata.nlink() != 1
        || metadata.uid() != 0
        || metadata.permissions().mode() & 0o022 != 0
        || metadata.permissions().mode() & 0o111 == 0
        || metadata.len() == 0
        || metadata.len() > 256 * 1024 * 1024
    {
        return Err(ToolError::Validation("Podman executable inode or mode is unsafe".into()));
    }
    let bytes = fs::read(path)
        .map_err(|_| ToolError::Validation("cannot read pinned Podman executable".into()))?;
    if sha256_hex(&bytes) != expected_sha {
        return Err(ToolError::Validation("Podman executable SHA-256 does not match operator pin".into()));
    }
    Ok(())
}

fn ensure_staging_root(path: &Path) -> Result<(), ToolError> {
    if !path.is_absolute() || path.components().any(|part| part == Component::ParentDir) {
        return Err(ToolError::Validation("compiler staging root must be absolute and normalized".into()));
    }
    if !path.exists() {
        fs::create_dir_all(path)
            .map_err(|_| ToolError::Execution("cannot create compiler staging root".into()))?;
        fs::set_permissions(path, fs::Permissions::from_mode(0o700))
            .map_err(|_| ToolError::Execution("cannot seal compiler staging root".into()))?;
    }
    let canonical = path.canonicalize()
        .map_err(|_| ToolError::Validation("compiler staging root cannot be canonicalized".into()))?;
    if canonical != path || !path.is_dir() {
        return Err(ToolError::Validation("compiler staging root cannot contain symlinks".into()));
    }
    let metadata = fs::symlink_metadata(path)
        .map_err(|_| ToolError::Validation("compiler staging root metadata unavailable".into()))?;
    if metadata.uid() != unsafe { libc::geteuid() } || metadata.permissions().mode() & 0o077 != 0 {
        return Err(ToolError::Validation("compiler staging root must be owned by the service UID and mode 0700".into()));
    }
    Ok(())
}

fn write_private_file(root: &Path, relative: &str, file: &StagedFile) -> Result<(), ToolError> {
    if !safe_source_path(relative) {
        return Err(ToolError::Validation("compiler source path is unsafe".into()));
    }
    let mut destination = root.to_path_buf();
    let segments: Vec<&str> = relative.split('/').collect();
    for segment in segments.iter().take(segments.len().saturating_sub(1)) {
        destination.push(segment);
        if !destination.exists() {
            fs::create_dir(&destination)
                .map_err(|_| ToolError::Execution("cannot create source directory".into()))?;
            fs::set_permissions(&destination, fs::Permissions::from_mode(0o700))
                .map_err(|_| ToolError::Execution("cannot seal source directory".into()))?;
        }
        let metadata = fs::symlink_metadata(&destination)
            .map_err(|_| ToolError::Execution("source directory metadata unavailable".into()))?;
        if !metadata.is_dir() || metadata.file_type().is_symlink() || metadata.uid() != unsafe { libc::geteuid() } {
            return Err(ToolError::Validation("source path traverses an unexpected inode".into()));
        }
    }
    destination.push(segments.last().expect("non-empty validated path"));
    let mut output = OpenOptions::new()
        .write(true)
        .create_new(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_CLOEXEC)
        .mode(if file.mode_bits == 33261 { 0o700 } else { 0o600 })
        .open(&destination)
        .map_err(|_| ToolError::Execution("cannot create private compiler source file".into()))?;
    output.write_all(&file.bytes)
        .map_err(|_| ToolError::Execution("cannot write private compiler source file".into()))?;
    output.sync_all()
        .map_err(|_| ToolError::Execution("cannot persist private compiler source file".into()))?;
    Ok(())
}

fn remove_private_workspace(root: &Path, workspace: &Path) -> io::Result<()> {
    if workspace.parent() != Some(root) || workspace.file_name().and_then(|name| name.to_str()).is_none() {
        return Err(io::Error::new(io::ErrorKind::PermissionDenied, "workspace escaped configured staging root"));
    }
    let metadata = fs::symlink_metadata(workspace)?;
    if !metadata.is_dir() || metadata.file_type().is_symlink() || metadata.uid() != unsafe { libc::geteuid() } {
        return Err(io::Error::new(io::ErrorKind::PermissionDenied, "workspace inode is not private"));
    }
    fs::remove_dir_all(workspace)
}

fn collect_junit_counts(workspace: &Path) -> Result<(u32, u32, u32, u32, Vec<u8>), ToolError> {
    let root = workspace.join("app/build/test-results/testDebugUnitTest");
    let metadata = fs::symlink_metadata(&root)
        .map_err(|_| ToolError::Execution("JUnit result directory is missing".into()))?;
    if !metadata.is_dir() || metadata.file_type().is_symlink() {
        return Err(ToolError::Validation("JUnit result directory is unsafe".into()));
    }
    let mut paths = Vec::new();
    for entry in fs::read_dir(&root)
        .map_err(|_| ToolError::Execution("cannot read JUnit result directory".into()))?
    {
        let entry = entry.map_err(|_| ToolError::Execution("cannot read JUnit result entry".into()))?;
        let path = entry.path();
        let name = entry.file_name().to_string_lossy().to_string();
        let meta = fs::symlink_metadata(&path)
            .map_err(|_| ToolError::Execution("JUnit result metadata unavailable".into()))?;
        if !meta.file_type().is_file() || meta.file_type().is_symlink() || !name.starts_with("TEST-") || !name.ends_with(".xml") {
            continue;
        }
        if meta.len() == 0 || meta.len() > MAX_JUNIT_FILE_BYTES as u64 {
            return Err(ToolError::Validation("JUnit report size is invalid".into()));
        }
        paths.push(path);
    }
    paths.sort();
    if paths.is_empty() {
        return Err(ToolError::Execution("Gradle did not produce any JUnit TEST-*.xml reports".into()));
    }
    let mut total_bytes = 0usize;
    let mut tests = 0u32;
    let mut failures = 0u32;
    let mut errors = 0u32;
    let mut skipped = 0u32;
    let mut combined = Vec::new();
    for path in paths {
        let bytes = fs::read(&path)
            .map_err(|_| ToolError::Execution("cannot read JUnit report".into()))?;
        total_bytes = total_bytes.saturating_add(bytes.len());
        if total_bytes > MAX_JUNIT_TOTAL_BYTES {
            return Err(ToolError::Validation("JUnit reports exceed the 8 MiB limit".into()));
        }
        let text = std::str::from_utf8(&bytes)
            .map_err(|_| ToolError::Validation("JUnit report is not UTF-8".into()))?;
        let counts = parse_junit_xml_counts(text)?;
        tests = tests.saturating_add(counts.0);
        failures = failures.saturating_add(counts.1);
        errors = errors.saturating_add(counts.2);
        skipped = skipped.saturating_add(counts.3);
        combined.extend_from_slice(&(bytes.len() as u64).to_be_bytes());
        combined.extend_from_slice(&bytes);
    }
    if tests > MAX_TESTS || failures > tests || errors > tests || skipped > tests
        || failures.saturating_add(errors).saturating_add(skipped) > tests
    {
        return Err(ToolError::Validation("JUnit report counters exceed permitted bounds".into()));
    }
    Ok((tests, failures, errors, skipped, combined))
}

fn parse_junit_xml_counts(xml: &str) -> Result<(u32, u32, u32, u32), ToolError> {
    let mut offset = 0usize;
    let mut totals = (0u32, 0u32, 0u32, 0u32);
    let mut suites = 0usize;
    while let Some(relative) = xml[offset..].find("<testsuite") {
        let start = offset + relative;
        let next = xml.as_bytes().get(start + "<testsuite".len()).copied().unwrap_or_default();
        if !matches!(next, b' ' | b'\t' | b'\r' | b'\n' | b'>') {
            offset = start + "<testsuite".len();
            continue;
        }
        let end = xml[start..].find('>')
            .map(|index| start + index)
            .ok_or_else(|| ToolError::Validation("JUnit testsuite tag is incomplete".into()))?;
        let tag = &xml[start..=end];
        let tests = xml_attribute(tag, "tests")?;
        let failures = xml_attribute(tag, "failures")?;
        let errors = xml_attribute(tag, "errors")?;
        let skipped = xml_attribute(tag, "skipped")?;
        totals.0 = totals.0.checked_add(tests).ok_or_else(|| ToolError::Validation("JUnit test total overflow".into()))?;
        totals.1 = totals.1.checked_add(failures).ok_or_else(|| ToolError::Validation("JUnit failure total overflow".into()))?;
        totals.2 = totals.2.checked_add(errors).ok_or_else(|| ToolError::Validation("JUnit error total overflow".into()))?;
        totals.3 = totals.3.checked_add(skipped).ok_or_else(|| ToolError::Validation("JUnit skipped total overflow".into()))?;
        suites += 1;
        offset = end + 1;
    }
    if suites == 0 { return Err(ToolError::Validation("JUnit report has no testsuite element".into())); }
    Ok(totals)
}

fn xml_attribute(tag: &str, key: &str) -> Result<u32, ToolError> {
    let needle = format!("{key}=\"");
    let start = tag.find(&needle)
        .map(|index| index + needle.len())
        .ok_or_else(|| ToolError::Validation("JUnit report is missing a required counter".into()))?;
    let end = tag[start..].find('"')
        .map(|index| start + index)
        .ok_or_else(|| ToolError::Validation("JUnit counter is incomplete".into()))?;
    tag[start..end].parse::<u32>()
        .map_err(|_| ToolError::Validation("JUnit counter is invalid".into()))
}

fn ctx_agent_id(_stage: &Stage, _request: &VerificationRequest, configured_agent: &str) -> String {
    configured_agent.to_owned()
}

fn begin_schema() -> Value {
    json!({
        "type":"object","additionalProperties":false,
        "required":["schema_version","task_id","task_name","source_commit_sha","source_tree_sha256","source_file_count","source_total_bytes"],
        "properties":{
            "schema_version":{"const":1},
            "task_id":{"type":"string","format":"uuid"},
            "task_name":{"const":GRADLE_TASK},
            "source_commit_sha":{"type":"string","pattern":"^(?:[0-9a-f]{40}|[0-9a-f]{64})$"},
            "source_tree_sha256":{"type":"string","pattern":"^[0-9a-f]{64}$"},
            "source_file_count":{"type":"integer","minimum":0,"maximum":MAX_FILES},
            "source_total_bytes":{"type":"integer","minimum":0,"maximum":MAX_TOTAL_BYTES}
        }
    })
}

fn file_schema() -> Value {
    json!({
        "type":"object","additionalProperties":false,
        "required":["schema_version","task_id","path","mode_bits","size_bytes","content_sha256"],
        "properties":{
            "schema_version":{"const":1},"task_id":{"type":"string","format":"uuid"},
            "path":{"type":"string","minLength":1,"maxLength":MAX_PATH_BYTES},
            "mode_bits":{"enum":[33188,33261]},
            "size_bytes":{"type":"integer","minimum":0,"maximum":MAX_FILE_BYTES},
            "content_sha256":{"type":"string","pattern":"^[0-9a-f]{64}$"}
        }
    })
}

fn chunk_schema() -> Value {
    json!({
        "type":"object","additionalProperties":false,
        "required":["schema_version","task_id","path","offset","chunk_sha256","content_base64"],
        "properties":{
            "schema_version":{"const":1},"task_id":{"type":"string","format":"uuid"},
            "path":{"type":"string","minLength":1,"maxLength":MAX_PATH_BYTES},
            "offset":{"type":"integer","minimum":0,"maximum":MAX_FILE_BYTES},
            "chunk_sha256":{"type":"string","pattern":"^[0-9a-f]{64}$"},
            "content_base64":{"type":"string","minLength":1,"maxLength":16384}
        }
    })
}

fn finish_file_schema() -> Value {
    json!({
        "type":"object","additionalProperties":false,
        "required":["schema_version","task_id","path","content_sha256","size_bytes"],
        "properties":{
            "schema_version":{"const":1},"task_id":{"type":"string","format":"uuid"},
            "path":{"type":"string","minLength":1,"maxLength":MAX_PATH_BYTES},
            "content_sha256":{"type":"string","pattern":"^[0-9a-f]{64}$"},
            "size_bytes":{"type":"integer","minimum":0,"maximum":MAX_FILE_BYTES}
        }
    })
}

fn finish_stage_schema() -> Value {
    json!({
        "type":"object","additionalProperties":false,
        "required":["schema_version","task_id","source_commit_sha","source_tree_sha256","source_file_count","source_total_bytes"],
        "properties":{
            "schema_version":{"const":1},"task_id":{"type":"string","format":"uuid"},
            "source_commit_sha":{"type":"string","pattern":"^(?:[0-9a-f]{40}|[0-9a-f]{64})$"},
            "source_tree_sha256":{"type":"string","pattern":"^[0-9a-f]{64}$"},
            "source_file_count":{"type":"integer","minimum":0,"maximum":MAX_FILES},
            "source_total_bytes":{"type":"integer","minimum":0,"maximum":MAX_TOTAL_BYTES}
        }
    })
}

pub async fn register_compiler_tools(
    config: CompilerConfig,
    runtime: &crate::runtime::OcafRuntime,
) -> Result<(), ToolError> {
    let service = CompilerService::from_config(config).await?;
    for operation in [
        CompilerOperation::Begin,
        CompilerOperation::File,
        CompilerOperation::Chunk,
        CompilerOperation::FileFinish,
        CompilerOperation::Finish,
        CompilerOperation::Verify,
    ] {
        runtime
            .register(
                CompilerToolExecutor::manifest(operation),
                CompilerToolExecutor::new(Arc::clone(&service), operation),
            )
            .await
            .map_err(|_| ToolError::Execution("compiler tool registration failed closed".into()))?;
    }
    tracing::info!("fixed Newdex compiler tools registered");
    Ok(())
}

pub fn validate_compiler_config(config: &CompilerConfig) -> Result<(), ToolError> {
    let valid_identifier = |value: &str| {
        !value.is_empty()
            && value.len() <= 128
            && value.bytes().all(|byte| {
                byte.is_ascii_alphanumeric() || b"._:-".contains(&byte)
            })
    };
    if !valid_identifier(&config.tenant_id)
        || !valid_identifier(&config.agent_id)
        || config.authenticated_principal != format!("{}:{}", config.tenant_id, config.agent_id)
        || config.toolchain_image.trim().is_empty()
        || config.toolchain_image.len() > 256
        || config.toolchain_image.contains(char::is_whitespace)
        || !config.toolchain_image.ends_with(&format!("@sha256:{}", config.toolchain_sha256))
        || !valid_sha256(&config.toolchain_sha256)
        || !valid_sha256(&config.podman_sha256)
        || config.receipt_key == [0u8; 32]
    {
        return Err(ToolError::Validation("compiler operator configuration is incomplete or invalid".into()));
    }
    if !config.podman_path.is_absolute()
        || !config.staging_root.is_absolute()
        || config.staging_root.components().any(|part| part == Component::ParentDir)
    {
        return Err(ToolError::Validation("compiler paths must be absolute and normalized".into()));
    }
    Ok(())
}


#[cfg(test)]
mod compiler_contract_tests {
    use super::*;

    #[test]
    fn source_tree_digest_matches_newgpt_v1_golden_vector() {
        let mut files = BTreeMap::new();
        files.insert(
            "README.md".to_owned(),
            StagedFile {
                mode_bits: 33188,
                size_bytes: 8,
                content_sha256: "da68f54607d5f5644954096ce1597c006c5bb9f2497e07441bf064b81003ef8a".into(),
                bytes: Vec::new(),
                complete: true,
            },
        );
        assert_eq!(
            source_tree_digest(&files).unwrap(),
            "2689164a5471e0cdf47d712966d4c13f8e165849dead1d88e0e671bfa89e3b57"
        );
    }

    #[test]
    fn source_paths_match_newdex_sensitive_and_internal_policy() {
        assert!(safe_source_path("README.md"));
        assert!(safe_source_path(".env.example"));
        for path in [
            ".env",
            ".env.local",
            ".netrc",
            ".npmrc",
            ".pypirc",
            ".git-credentials",
            "config/credentials.json",
            "secrets/token.txt",
            "id_rsa",
            "id_ed25519",
            "client/private.key",
            "certs/client.pem",
            "tokens/access.token",
            "backup/client.p12",
            ".newdex-recovery/state.json",
            "src/file.newdex-tmp-123",
            "src/file.newdex-backup-123",
            ".git/config",
            "../escape",
            "C:/escape",
            "src\\escape",
        ] {
            assert!(!safe_source_path(path), "sensitive path must be rejected: {path}");
        }
    }

    #[test]
    fn compiler_receipt_hmac_matches_newgpt_v1_golden_vector() {
        let receipt = CompilerReceipt {
            schema_version: 1,
            tenant_id: "tenant-a".into(),
            agent_id: "newgpt-android".into(),
            task_id: "123e4567-e89b-12d3-a456-426614174000".into(),
            task_name: "android.testDebugUnitTest".into(),
            source_commit_sha: "1".repeat(40),
            source_tree_sha256: "2".repeat(64),
            source_file_count: 1,
            source_total_bytes: 3,
            toolchain_image_sha256: "3".repeat(64),
            exit_code: 0,
            tests_run: 5,
            tests_failed: 0,
            tests_errors: 0,
            tests_skipped: 0,
            output_sha256: "4".repeat(64),
            elapsed_ms: 42_000,
            completed_unix_secs: 1_796_731_200,
        };
        let mut mac = HmacSha256::new_from_slice(&(1u8..=32).collect::<Vec<_>>()).unwrap();
        mac.update(&receipt.canonical_payload().unwrap());
        assert_eq!(
            hex_lower(&mac.finalize().into_bytes()),
            "4f66bad815b2d33f6b4bae1d7aed313291d7fa81f3ce5c3cbde3383fd721c2fd"
        );
    }

    #[test]
    fn compiler_request_rejects_noncanonical_task_and_source_identifiers() {
        let valid = VerificationRequest {
            schema_version: 1,
            task_id: "123e4567-e89b-12d3-a456-426614174000".into(),
            task_name: GRADLE_TASK.into(),
            source_commit_sha: "1".repeat(40),
            source_tree_sha256: "2".repeat(64),
            source_file_count: 2,
            source_total_bytes: 3_000,
        };
        assert!(valid.validate().is_ok());
        let mut invalid = valid.clone();
        invalid.task_name = "android.assembleRelease".into();
        assert!(invalid.validate().is_err());
        let mut invalid = valid.clone();
        invalid.source_tree_sha256 = "A".repeat(64);
        assert!(invalid.validate().is_err());
        let mut invalid = valid;
        invalid.task_id = "123E4567-E89B-12D3-A456-426614174000".into();
        assert!(invalid.validate().is_err());
    }

    #[test]
    fn compiler_operation_names_are_closed_and_exact() {
        assert!(CompilerOperation::from_tool_name("compiler.verify").is_some());
        assert!(CompilerOperation::from_tool_name("compiler.stage.chunk").is_some());
        assert!(CompilerOperation::from_tool_name("compiler.shell").is_none());
        assert!(CompilerOperation::from_tool_name("compiler.stage.exec").is_none());
    }


    fn test_service() -> CompilerService {
        let config = CompilerConfig {
            tenant_id: "tenant-a".into(),
            agent_id: "newgpt-android".into(),
            authenticated_principal: "tenant-a:newgpt-android".into(),
            toolchain_image: format!("registry.example/compiler@sha256:{}", "a".repeat(64)),
            toolchain_sha256: "a".repeat(64),
            podman_path: PathBuf::from("/usr/bin/podman"),
            podman_sha256: "b".repeat(64),
            staging_root: PathBuf::from("/tmp/ocaf-compiler-contract-tests"),
            receipt_key: [0x11; 32],
        };
        let runner = PodmanRunner {
            podman_path: config.podman_path.clone(),
            toolchain_image: config.toolchain_image.clone(),
            toolchain_sha256: config.toolchain_sha256.clone(),
            staging_root: config.staging_root.clone(),
        };
        CompilerService {
            config,
            runner,
            store: Mutex::new(StageStore::default()),
        }
    }

    fn test_context() -> ExecutionContext {
        ExecutionContext {
            agent_id: "tenant-a:newgpt-android".into(),
            deadline_ms: 60_000,
            correlation_id: "compiler-contract-test".into(),
        }
    }

    fn test_request() -> VerificationRequest {
        let bytes = b"abc";
        let mut files = BTreeMap::new();
        files.insert(
            "README.md".to_owned(),
            StagedFile {
                mode_bits: 33188,
                size_bytes: bytes.len() as u64,
                content_sha256: sha256_hex(bytes),
                bytes: bytes.to_vec(),
                complete: true,
            },
        );
        VerificationRequest {
            schema_version: 1,
            task_id: "123e4567-e89b-12d3-a456-426614174000".into(),
            task_name: GRADLE_TASK.into(),
            source_commit_sha: "1".repeat(40),
            source_tree_sha256: source_tree_digest(&files).unwrap(),
            source_file_count: 1,
            source_total_bytes: bytes.len() as u64,
        }
    }

    async fn stage_valid_source(
        service: &CompilerService,
        context: &ExecutionContext,
    ) -> VerificationRequest {
        let request = test_request();
        service.execute(
            CompilerOperation::Begin,
            serde_json::to_value(&request).unwrap(),
            context,
        ).await.unwrap();

        let file_hash = sha256_hex(b"abc");
        let file = json!({
            "schema_version": 1,
            "task_id": request.task_id,
            "path": "README.md",
            "mode_bits": 33188,
            "size_bytes": 3,
            "content_sha256": file_hash
        });
        let opened = service.execute(CompilerOperation::File, file, context).await.unwrap();
        let opened: Value = serde_json::from_str(&opened).unwrap();
        assert_eq!(opened["next_offset"], 0);

        let chunk = json!({
            "schema_version": 1,
            "task_id": request.task_id,
            "path": "README.md",
            "offset": 0,
            "chunk_sha256": file_hash,
            "content_base64": B64.encode(b"abc")
        });
        let first = service.execute(
            CompilerOperation::Chunk, chunk.clone(), context
        ).await.unwrap();
        let repeated = service.execute(
            CompilerOperation::Chunk, chunk, context
        ).await.unwrap();
        assert_eq!(
            serde_json::from_str::<Value>(&first).unwrap()["next_offset"],
            3
        );
        assert_eq!(first, repeated, "an identical retry must be idempotent");

        let conflict = json!({
            "schema_version": 1,
            "task_id": request.task_id,
            "path": "README.md",
            "offset": 0,
            "chunk_sha256": sha256_hex(b"abd"),
            "content_base64": B64.encode(b"abd")
        });
        assert!(matches!(
            service.execute(CompilerOperation::Chunk, conflict, context).await,
            Err(ToolError::Validation(_))
        ), "a different chunk at an acknowledged offset must be rejected");

        let finish_file = json!({
            "schema_version": 1,
            "task_id": request.task_id,
            "path": "README.md",
            "content_sha256": file_hash,
            "size_bytes": 3
        });
        service.execute(
            CompilerOperation::FileFinish, finish_file, context
        ).await.unwrap();

        let finish_stage = FinishStageRequest {
            schema_version: 1,
            task_id: request.task_id.clone(),
            source_commit_sha: request.source_commit_sha.clone(),
            source_tree_sha256: request.source_tree_sha256.clone(),
            source_file_count: request.source_file_count,
            source_total_bytes: request.source_total_bytes,
        };
        service.execute(
            CompilerOperation::Finish,
            serde_json::to_value(finish_stage).unwrap(),
            context,
        ).await.unwrap();
        request
    }

    #[tokio::test]
    async fn compiler_stage_is_idempotent_source_bound_and_sealed_at_ready() {
        let service = test_service();
        let context = test_context();
        let request = stage_valid_source(&service, &context).await;

        let repeated_begin = service.execute(
            CompilerOperation::Begin,
            serde_json::to_value(&request).unwrap(),
            &context,
        ).await.unwrap();
        let begin: Value = serde_json::from_str(&repeated_begin).unwrap();
        assert_eq!(begin["accepted"], true);
        assert_eq!(begin["source_tree_sha256"], request.source_tree_sha256);

        let repeated_file = json!({
            "schema_version": 1,
            "task_id": request.task_id,
            "path": "README.md",
            "mode_bits": 33188,
            "size_bytes": 3,
            "content_sha256": sha256_hex(b"abc")
        });
        let file_ack = service.execute(
            CompilerOperation::File, repeated_file, &context
        ).await.unwrap();
        let file_ack: Value = serde_json::from_str(&file_ack).unwrap();
        assert_eq!(file_ack["next_offset"], 3);

        let extra_file = json!({
            "schema_version": 1,
            "task_id": request.task_id,
            "path": "Extra.kt",
            "mode_bits": 33188,
            "size_bytes": 0,
            "content_sha256": sha256_hex(b"")
        });
        assert!(matches!(
            service.execute(CompilerOperation::File, extra_file, &context).await,
            Err(ToolError::Validation(_))
        ), "READY stage must not accept another source file");

        let store = service.store.lock().await;
        let stage = store.stages.get(&request.task_id).unwrap();
        assert_eq!(stage.status, StageStatus::Ready);
        assert_eq!(stage.files.len(), 1);
        assert_eq!(source_tree_digest(&stage.files).unwrap(), request.source_tree_sha256);
    }

    #[tokio::test]
    async fn compiler_stage_rejects_peer_mismatch_and_tree_tampering() {
        let service = test_service();
        let context = test_context();
        let request = test_request();

        let wrong_peer = ExecutionContext {
            agent_id: "tenant-a:other-peer".into(),
            deadline_ms: 60_000,
            correlation_id: "wrong-peer".into(),
        };
        assert!(matches!(
            service.execute(
                CompilerOperation::Begin,
                serde_json::to_value(&request).unwrap(),
                &wrong_peer
            ).await,
            Err(ToolError::Validation(_))
        ));

        service.execute(
            CompilerOperation::Begin,
            serde_json::to_value(&request).unwrap(),
            &context,
        ).await.unwrap();

        let invalid_finish = FinishStageRequest {
            schema_version: 1,
            task_id: request.task_id,
            source_commit_sha: request.source_commit_sha,
            source_tree_sha256: "9".repeat(64),
            source_file_count: request.source_file_count,
            source_total_bytes: request.source_total_bytes,
        };
        assert!(matches!(
            service.execute(
                CompilerOperation::Finish,
                serde_json::to_value(invalid_finish).unwrap(),
                &context
            ).await,
            Err(ToolError::Validation(_))
        ), "a tree digest different from the original request must be rejected");
    }

    #[test]
    fn compiler_receipt_debug_and_errors_never_expose_secret_key() {
        let config = CompilerConfig {
            tenant_id: "tenant-a".into(),
            agent_id: "newgpt-android".into(),
            authenticated_principal: "tenant-a:newgpt-android".into(),
            toolchain_image: "registry.example/compiler@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa".into(),
            toolchain_sha256: "a".repeat(64),
            podman_path: PathBuf::from("/usr/bin/podman"),
            podman_sha256: "b".repeat(64),
            staging_root: PathBuf::from("/var/lib/ocaf/compiler"),
            receipt_key: [0x5a; 32],
        };
        let debug = format!("{config:?}");
        assert!(debug.contains("[REDACTED]"));
        assert!(!debug.contains("5a5a"));
    }
}
