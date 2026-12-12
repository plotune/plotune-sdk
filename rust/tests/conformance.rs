//! The Python SDK's conformance suite against the Rust fixtures.
//! Skipped when plotune-conformance is not installed (pip install plotune-sdk).

use std::path::PathBuf;
use std::process::Command;

fn available() -> bool {
    Command::new("plotune-conformance").arg("--help").output().is_ok_and(|o| o.status.success())
}

fn fixture(name: &str) -> String {
    let status = Command::new(env!("CARGO")).args(["build", "--quiet", "--example", name]).status().unwrap();
    assert!(status.success());
    let mut path = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    path.extend(["target", "debug", "examples", name]);
    path.display().to_string()
}

fn conformance(name: &str, extra: &[&str]) {
    if !available() {
        eprintln!("skipped: plotune-conformance is not installed");
        return;
    }
    let output = Command::new("plotune-conformance").arg("--command").arg(fixture(name)).args(extra).output().unwrap();
    assert!(output.status.success(), "{}{}", String::from_utf8_lossy(&output.stdout), String::from_utf8_lossy(&output.stderr));
}

#[test]
fn every_feature_passes_the_conformance_suite() {
    conformance("fixture-extension", &["--full"]);
}

#[test]
fn panels_replay_the_contract_transcript() {
    let transcript = concat!(env!("CARGO_MANIFEST_DIR"), "/../tests/contract/panels.ndjson");
    conformance("fixture-panels-bench", &["--replay", transcript]);
}
