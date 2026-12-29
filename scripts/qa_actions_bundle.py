#!/usr/bin/env python3
"""
Delegated QA test-bundle builder for mastercoin-MSC/mastercoin-core.

Per CONTRIBUTING.md: "QA execution (suite runs, reproductions, test matrices)
may be delegated to anyone; verdicts may not."

For a PR at an exact head SHA, this script:
1. Verifies the live PR head SHA matches --sha (fails closed on mismatch).
2. Gathers existing GitHub Actions workflow runs for that exact head SHA on
   mastercoin-MSC/mastercoin-core (run URLs, conclusions, job summaries).
3. Optionally dispatches and waits for a targeted/missing suite run on
   voantony/mastercoin-qa-runner (.github/workflows/qa-suite.yml) for that
   exact PR + head SHA, downloads the artifact, and verifies its head SHA
   and SHA-256 checksums.
4. Writes a deterministic bundle (bundle.json, full.log, SUMMARY.md, SHA256SUMS)
   that reviewers (Gemini, Muse, Claude) verify against git rev-parse HEAD.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

TARGET_REPO = "mastercoin-MSC/mastercoin-core"
RUNNER_REPO = "voantony/mastercoin-qa-runner"
RUNNER_WORKFLOW = "qa-suite.yml"


def run_gh(args: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["gh", *args],
        text=True,
        capture_output=True,
        check=check,
    )


def verify_pr_head(pr: int, expected_sha: str) -> dict[str, Any]:
    res = run_gh([
        "pr", "view", str(pr), "-R", TARGET_REPO,
        "--json", "number,state,title,headRefName,headRefOid,url",
    ])
    data = json.loads(res.stdout)
    live_sha = data["headRefOid"]
    if live_sha != expected_sha:
        raise SystemExit(
            f"REFUSED: PR #{pr} live head SHA {live_sha} != expected {expected_sha}"
        )
    if data["state"] != "OPEN":
        raise SystemExit(f"REFUSED: PR #{pr} is {data['state']}, not OPEN")
    return data


def gather_existing_actions(head_sha: str) -> list[dict[str, Any]]:
    res = run_gh([
        "api",
        f"repos/{TARGET_REPO}/actions/runs?head_sha={head_sha}&per_page=30",
    ])
    payload = json.loads(res.stdout)
    runs = []
    for r in payload.get("workflow_runs", []):
        runs.append({
            "conclusion": r.get("conclusion"),
            "id": r["id"],
            "name": r["name"],
            "status": r["status"],
            "url": r["html_url"],
        })
    runs.sort(key=lambda x: (x["name"], x["id"]))
    return runs


def dispatch_custom_run(
    pr: int,
    head_sha: str,
    crate: str,
    profile: str,
    extra_args: str,
    run_ignored: bool,
    wait: bool,
) -> dict[str, Any]:
    before_ids = set()
    r0 = run_gh([
        "api",
        f"repos/{RUNNER_REPO}/actions/workflows/{RUNNER_WORKFLOW}/runs?per_page=10",
    ])
    for w in json.loads(r0.stdout).get("workflow_runs", []):
        before_ids.add(w["id"])

    cmd = [
        "workflow", "run", RUNNER_WORKFLOW,
        "-R", RUNNER_REPO,
        "-f", f"pr_number={pr}",
        "-f", f"head_sha={head_sha}",
        "-f", f"crate={crate}",
        "-f", f"profile={profile}",
        "-f", f"extra_args={extra_args}",
        "-f", f"run_ignored={'true' if run_ignored else 'false'}",
    ]
    run_gh(cmd)

    run_obj = None
    for _ in range(30):
        time.sleep(2)
        r1 = run_gh([
            "api",
            f"repos/{RUNNER_REPO}/actions/workflows/{RUNNER_WORKFLOW}/runs?per_page=10",
        ])
        for w in json.loads(r1.stdout).get("workflow_runs", []):
            if w["id"] not in before_ids:
                run_obj = w
                break
        if run_obj:
            break
    if not run_obj:
        raise SystemExit("ERROR: dispatched workflow run did not appear in API")

    run_id = run_obj["id"]
    run_url = run_obj["html_url"]
    if not wait:
        return {"id": run_id, "status": run_obj["status"], "url": run_url}

    while True:
        r2 = run_gh(["api", f"repos/{RUNNER_REPO}/actions/runs/{run_id}"])
        cur = json.loads(r2.stdout)
        if cur["status"] == "completed":
            return {
                "conclusion": cur.get("conclusion"),
                "id": run_id,
                "status": cur["status"],
                "url": cur["html_url"],
            }
        time.sleep(10)


def collect_custom_run_artifact(run_id: int, expected_sha: str, out_dir: Path) -> tuple[dict[str, Any], bytes]:
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        run_gh([
            "run", "download", str(run_id),
            "-R", RUNNER_REPO,
            "-D", str(td_path),
        ])
        # Find manifest.json and suite.log
        manifests = list(td_path.rglob("manifest.json"))
        logs = list(td_path.rglob("suite.log"))
        if not manifests or not logs:
            raise SystemExit(f"ERROR: artifact for run {run_id} missing manifest.json or suite.log")
        manifest = json.loads(manifests[0].read_text(encoding="utf-8"))
        log_bytes = logs[0].read_bytes()
        if manifest.get("head_sha") != expected_sha:
            raise SystemExit(
                f"REFUSED: artifact head_sha {manifest.get('head_sha')} != expected {expected_sha}"
            )
        actual_sha256 = hashlib.sha256(log_bytes).hexdigest()
        if manifest.get("log_sha256") != actual_sha256:
            raise SystemExit(
                f"REFUSED: artifact log_sha256 mismatch ({manifest.get('log_sha256')} != {actual_sha256})"
            )
        return manifest, log_bytes


def build_bundle(
    pr_info: dict[str, Any],
    existing_runs: list[dict[str, Any]],
    custom_manifest: dict[str, Any] | None,
    custom_log_bytes: bytes | None,
    out_dir: Path,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    full_log_path = out_dir / "full.log"
    if custom_log_bytes is not None:
        full_log_path.write_bytes(custom_log_bytes)
    else:
        full_log_path.write_text(
            f"# Existing Actions runs for {TARGET_REPO} PR #{pr_info['number']} @ {pr_info['headRefOid']}\n"
            + json.dumps(existing_runs, indent=2, sort_keys=True)
            + "\n",
            encoding="utf-8",
        )
    log_sha256 = hashlib.sha256(full_log_path.read_bytes()).hexdigest()

    bundle: dict[str, Any] = {
        "actions_runs": existing_runs,
        "commands": custom_manifest["commands"] if custom_manifest else [],
        "counts": custom_manifest["counts"] if custom_manifest else {"failed": 0, "ignored": 0, "passed": 0},
        "custom_actions_run": (
            {
                "conclusion": "success" if custom_manifest["exit_codes"]["main"] == 0 and custom_manifest["exit_codes"]["ignored"] == 0 else "failure",
                "exit_codes": custom_manifest["exit_codes"],
                "url": custom_manifest["actions_run_url"],
            }
            if custom_manifest
            else None
        ),
        "head_sha": pr_info["headRefOid"],
        "log_file": "full.log",
        "log_sha256": log_sha256,
        "pr": pr_info["number"],
        "repo": TARGET_REPO,
        "schema": 1,
        "toolchain": custom_manifest["toolchain"] if custom_manifest else {},
    }

    bundle_json_path = out_dir / "bundle.json"
    bundle_json_text = json.dumps(bundle, indent=2, sort_keys=True) + "\n"
    bundle_json_path.write_text(bundle_json_text, encoding="utf-8")
    bundle_sha256 = hashlib.sha256(bundle_json_text.encode("utf-8")).hexdigest()

    # Extract test-result summary lines from full.log for compact prompt inclusion
    log_text = full_log_path.read_text(encoding="utf-8", errors="replace")
    result_lines = [
        line.strip()
        for line in log_text.splitlines()
        if line.strip().startswith("Running ") or line.strip().startswith("test result:")
    ]

    summary_lines = [
        f"# Delegated GitHub Actions QA Test Bundle — PR #{pr_info['number']}",
        f"- Repo: `{TARGET_REPO}`",
        f"- PR: #{pr_info['number']} (`{pr_info['title']}`)",
        f"- Exact head SHA: `{pr_info['headRefOid']}`",
        f"- Bundle JSON SHA-256: `{bundle_sha256}`",
        f"- Full log SHA-256: `{log_sha256}`",
    ]
    if custom_manifest:
        tc = custom_manifest["toolchain"]
        summary_lines.extend([
            f"- Toolchain: `{tc.get('rustc', '')}` / `{tc.get('cargo', '')}` / `{tc.get('host', '')}`",
            f"- Delegated Actions Run URL: {custom_manifest['actions_run_url']}",
            f"- Commands:",
            *[f"  - `{c}`" for c in custom_manifest["commands"]],
            f"- Counts: **{custom_manifest['counts']['passed']} passed, {custom_manifest['counts']['failed']} failed, {custom_manifest['counts']['ignored']} ignored**",
        ])
    summary_lines.append("- Existing mastercoin-core Actions runs at this exact SHA:")
    for r in existing_runs:
        summary_lines.append(f"  - {r['name']}: {r['status']}/{r['conclusion']} ({r['url']})")
    if result_lines:
        summary_lines.append("- Per-binary test summaries (from full.log):")
        for rl in result_lines[:40]:
            summary_lines.append(f"  - `{rl}`")

    summary_path = out_dir / "SUMMARY.md"
    summary_text = "\n".join(summary_lines) + "\n"
    summary_path.write_text(summary_text, encoding="utf-8")

    # Deterministic SHA256SUMS
    sums = []
    for name in ["SUMMARY.md", "bundle.json", "full.log"]:
        h = hashlib.sha256((out_dir / name).read_bytes()).hexdigest()
        sums.append(f"{h}  {name}")
    (out_dir / "SHA256SUMS").write_text("\n".join(sums) + "\n", encoding="utf-8")
    return out_dir


def main() -> None:
    ap = argparse.ArgumentParser(description="Gather/run delegated GitHub Actions QA test bundle")
    ap.add_argument("--pr", type=int, required=True)
    ap.add_argument("--sha", required=True, help="Exact 40-char commit SHA")
    ap.add_argument("--crate", default="mastercoin-swap")
    ap.add_argument("--profile", default="release", choices=["release", "debug"])
    ap.add_argument("--extra-args", default="")
    ap.add_argument("--run-ignored", action="store_true")
    ap.add_argument("--run-missing", action="store_true", help="Dispatch voantony/mastercoin-qa-runner workflow")
    ap.add_argument("--collect-run-id", type=int, default=0, help="Collect an already-completed runner run ID")
    ap.add_argument("--no-wait", action="store_true", help="With --run-missing, dispatch and print run_id without waiting")
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()

    pr_info = verify_pr_head(args.pr, args.sha)
    existing_runs = gather_existing_actions(args.sha)

    custom_manifest = None
    custom_log_bytes = None
    out_dir = Path(args.out_dir)

    if args.collect_run_id:
        custom_manifest, custom_log_bytes = collect_custom_run_artifact(args.collect_run_id, args.sha, out_dir)
    elif args.run_missing:
        run_info = dispatch_custom_run(
            args.pr, args.sha, args.crate, args.profile, args.extra_args, args.run_ignored, wait=not args.no_wait
        )
        if args.no_wait:
            print(json.dumps(run_info, indent=2, sort_keys=True))
            return
        if run_info.get("conclusion") != "success":
            print(f"WARNING: Actions run {run_info['id']} concluded {run_info.get('conclusion')}: {run_info['url']}", file=sys.stderr)
        custom_manifest, custom_log_bytes = collect_custom_run_artifact(run_info["id"], args.sha, out_dir)

    build_bundle(pr_info, existing_runs, custom_manifest, custom_log_bytes, out_dir)
    print(json.dumps({
        "bundle_dir": str(out_dir),
        "pr": args.pr,
        "head_sha": args.sha,
        "summary": str(out_dir / "SUMMARY.md"),
    }, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
