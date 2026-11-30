use ocaf_runtime::omega_x_evolution::{
    validate_research_report, EvolutionError, ResearchRequest, OMEGA_X_REFERENCE_COMMIT,
};
use serde_json::{json, Value};

fn request() -> ResearchRequest {
    ResearchRequest {
        tenant: "tenant-a".into(),
        workflow_id: "workflow-a".into(),
        agent_id: "OCAF-AGENT-001".into(),
        base_commit: "a".repeat(40),
        rounds: 1,
        population: 2,
        generations: 1,
        seed: 42,
    }
}

fn report() -> Value {
    let workflow = json!({"operators":["ratio"],"attempts":1});
    json!({
        "training_seeds":[5,7], "validation_seeds":[11,13],
        "history":[{"round":0,"workflow":{"operators":["sample"],"attempts":1},"training":[[0.5,0.7,10],[0.5,0.7,10]]},{"round":0,"workflow":workflow.clone(),"training":[[0.6,0.7,10],[0.6,0.7,10]]}],
        "evaluated_workflows":2,
        "challenger":workflow.clone(),
        "validation_baseline":[[0.5,0.5,10],[0.5,0.5,10]],
        "validation_challenger":[[0.6,0.5,10],[0.6,0.5,10]],
        "promoted":true,"selected":workflow,
        "total_run_budget_bound":8000
    })
}

fn validate(r: &ResearchRequest, v: &Value) -> Result<bool, EvolutionError> {
    validate_research_report("tenant-a", r, &serde_json::to_vec(v).unwrap())
}

#[test]
fn accepts_consistent_benchmark_improvement_only() {
    assert!(validate(&request(), &report()).unwrap());
    assert_eq!(OMEGA_X_REFERENCE_COMMIT.len(), 40);
}

#[test]
fn rejects_tenant_mismatch() {
    let mut r = request();
    r.tenant = "tenant-b".into();
    assert!(matches!(validate(&r, &report()), Err(EvolutionError::Denied)));
}

#[test]
fn rejects_excessive_budget_and_invalid_ids() {
    let mut r = request();
    r.population = 7;
    assert!(validate(&r, &report()).is_err());
    r.population = 2;
    r.agent_id = "../agent".into();
    assert!(validate(&r, &report()).is_err());
}

#[test]
fn rejects_forged_promotion_on_regression() {
    let mut v = report();
    v["validation_challenger"][0][1] = json!(0.4);
    assert!(validate(&request(), &v).is_err());
}

#[test]
fn accepts_non_improvement_without_selected_workflow() {
    let mut v = report();
    v["validation_challenger"] = v["validation_baseline"].clone();
    v["promoted"] = json!(false);
    v["selected"] = Value::Null;
    assert!(!validate(&request(), &v).unwrap());
}

#[test]
fn rejects_changed_seeds_and_budget_claim() {
    let mut v = report();
    v["validation_seeds"] = json!([5,7]);
    assert!(validate(&request(), &v).is_err());
    let mut v = report();
    v["total_run_budget_bound"] = json!(1);
    assert!(validate(&request(), &v).is_err());
}

#[test]
fn rejects_unrecognized_workflow_and_unknown_fields() {
    let mut v = report();
    v["challenger"]["operators"] = json!(["execute_shell"]);
    assert!(validate(&request(), &v).is_err());
    let mut v = report();
    v["release_admission"] = json!("ALLOW");
    assert!(validate(&request(), &v).is_err());
}

#[test]
fn rejects_unseen_challenger_and_duplicate_history() {
    let mut v = report();
    v["challenger"]["operators"] = json!(["sample"]);
    v["selected"] = v["challenger"].clone();
    assert!(validate(&request(), &v).is_err());
    let mut v = report();
    let item = v["history"][0].clone();
    v["history"].as_array_mut().unwrap().push(item);
    v["evaluated_workflows"] = json!(3);
    assert!(validate(&request(), &v).is_err());
}

#[test]
fn rejects_excessive_report_and_malformed_json() {
    assert!(validate_research_report("tenant-a", &request(), &vec![b' '; 262_145]).is_err());
    assert!(validate_research_report("tenant-a", &request(), b"{").is_err());
}

#[cfg(unix)]
#[tokio::test]
async fn unavailable_engine_does_not_fallback() {
    use ocaf_runtime::omega_x_evolution::OmegaXResearchAdapter;
    use std::time::Duration;
    let dir = tempfile::tempdir().unwrap();
    let adapter = OmegaXResearchAdapter::new(
        "/bin/false".into(), dir.path().into(), Duration::from_secs(2),
    ).unwrap();
    assert!(adapter.run("tenant-a", request()).await.is_err());
}

#[test]
fn rejects_challenger_that_is_not_best_training_workflow() {
    let mut v = report();
    v["history"][0]["training"][0][0] = json!(1.0);
    assert!(validate(&request(), &v).is_err());
}

#[test]
fn tie_break_matches_upstream_operator_lexical_order() {
    let mut v = report();
    v["history"][0]["training"] = v["history"][1]["training"].clone();
    assert!(validate(&request(), &v).is_err());
    v["challenger"] = v["history"][0]["workflow"].clone();
    v["selected"] = v["challenger"].clone();
    assert!(validate(&request(), &v).unwrap());
}

#[test]
fn accepts_failed_holdout_as_rejection_only() {
    let mut v = report();
    v["validation_challenger"][0][1] = json!(-1.0);
    assert!(validate(&request(), &v).is_err());
    v["promoted"] = json!(false);
    v["selected"] = Value::Null;
    assert!(!validate(&request(), &v).unwrap());
}

#[test]
fn rejects_impossible_history_and_fractional_credit() {
    let mut v = report();
    v["history"][0]["workflow"]["operators"] = json!(["refine"]);
    assert!(validate(&request(), &v).is_err());
    let mut v = report();
    v["history"][1]["training"][0][2] = json!(0.5);
    assert!(validate(&request(), &v).is_err());
}

#[test]
fn rejects_noncanonical_missing_holdout_sentinel() {
    let mut v = report();
    v["validation_challenger"][0][1] = json!(-0.5);
    v["promoted"] = json!(false);
    v["selected"] = Value::Null;
    assert!(validate(&request(), &v).is_err());
}

#[test]
fn rejects_out_of_order_history() {
    let mut r = request();
    r.rounds = 2;
    let mut v = report();
    v["total_run_budget_bound"] = json!(12000);
    v["history"].as_array_mut().unwrap().insert(0, json!({
        "round":1, "workflow":{"operators":["refine"],"attempts":1},
        "training":[[0.4,0.5,10],[0.4,0.5,10]]
    }));
    v["evaluated_workflows"] = json!(3);
    assert!(validate(&r, &v).is_err());
}
