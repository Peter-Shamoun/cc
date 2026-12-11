#!/usr/bin/env python3
"""
ECS Deployment Script for GitHub Actions

Invokes the ClaimClarity deployer Lambda for the ingestion image, then
optionally waits for its ECS service to stabilise. The Lambda registers a
task definition revision for the image, points the service at it and
restarts it. Ported from dna.app.agentflow's .github/scripts/deploy.py
(same Lambda payload), trimmed to the single ingestion target.

Usage (called by .github/workflows/deploy.yml):
    python .github/scripts/deploy.py \
        --region us-west-2 \
        --lambda-function dev-example-deployment-function \
        --tag edge \
        --repository example/ingestion \
        --digest sha256:abc123... \
        --wait

--digest is optional. When provided it pins the deployment to the exact
image the build job pushed, avoiding a TOCTOU race where the ECR tag is
overwritten between push and deploy. When omitted, the script looks the
digest up in ECR by tag.

Exit codes:
    0  The deployment succeeded (and the service is stable, if --wait).
    1  The deployment failed.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

import boto3
import botocore.config
import botocore.exceptions

# ---------------------------------------------------------------------------
# Logging — logging.StreamHandler.emit() acquires a per-handler lock so each
# log line is atomic, preventing interleaved output from concurrent threads.
# ---------------------------------------------------------------------------
logging.basicConfig(
    format="%(message)s",
    level=logging.INFO,
    stream=sys.stdout,
)
log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
ECS_WAIT_DELAY_SECONDS = 15
ECS_WAIT_MAX_ATTEMPTS = 40  # 15s * 40 = 10 minutes
# Deployment rollout states (ECS API)
ROLLOUT_COMPLETED = "COMPLETED"
ROLLOUT_FAILED = "FAILED"
ROLLOUT_IN_PROGRESS = "IN_PROGRESS"

# Lambda invocation retry settings — covers transient failures that escape
# the SDK's built-in adaptive retry (connection resets, brief outages).
LAMBDA_INVOKE_MAX_ATTEMPTS = 3
LAMBDA_INVOKE_RETRY_DELAY = 5  # seconds (multiplied by attempt number)


@dataclass
class _DeploymentSnapshot:
    """Point-in-time view of a PRIMARY ECS deployment."""

    rollout_state: str = "UNKNOWN"
    rollout_reason: str = ""
    desired_count: int = 0
    running_count: int = 0
    pending_count: int = 0
    failed_tasks: int = 0


def _describe_primary_deployment(ecs_client, cluster: str, service: str) -> _DeploymentSnapshot:
    """Return a snapshot of the PRIMARY deployment for *service*."""
    try:
        resp = ecs_client.describe_services(cluster=cluster, services=[service])
        for svc in resp.get("services", []):
            for dep in svc.get("deployments", []):
                if dep.get("status") == "PRIMARY":
                    return _DeploymentSnapshot(
                        rollout_state=dep.get("rolloutState", "UNKNOWN"),
                        rollout_reason=dep.get("rolloutStateReason", ""),
                        desired_count=dep.get("desiredCount", 0),
                        running_count=dep.get("runningCount", 0),
                        pending_count=dep.get("pendingCount", 0),
                        failed_tasks=dep.get("failedTasks", 0),
                    )
    except Exception as exc:
        return _DeploymentSnapshot(rollout_reason=str(exc))
    return _DeploymentSnapshot(rollout_reason="no PRIMARY deployment found")


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class DeployTarget:
    """A single image that was pushed and needs to be deployed."""

    name: str  # always "ingestion"; labels log lines and the step summary
    repository: str  # ECR repo name, e.g. "example/ingestion"
    tag: str
    digest: str = ""


@dataclass
class DeployResult:
    """Lambda response for a single target."""

    target: str
    action: str = ""
    task_definition_arn: str = ""
    cluster: str = ""
    service: str = ""
    service_updated: bool = False
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.error == ""


@dataclass
class DeploySummary:
    """Collects results across all targets for reporting."""

    results: list[DeployResult] = field(default_factory=list)
    wait_success: bool | None = None  # None = wait not requested

    @property
    def all_ok(self) -> bool:
        if not all(r.ok for r in self.results):
            return False
        if self.wait_success is not None and not self.wait_success:
            return False
        return True


# ---------------------------------------------------------------------------
# ECR helpers
# ---------------------------------------------------------------------------


def get_image_digest(ecr_client, repository: str, tag: str) -> str:
    """Fetch the image digest for a given repository:tag from ECR."""
    resp = ecr_client.describe_images(
        repositoryName=repository,
        imageIds=[{"imageTag": tag}],
    )
    details = resp.get("imageDetails", [])
    if not details:
        raise RuntimeError(f"No image found for {repository}:{tag} — was the push successful?")
    return details[0]["imageDigest"]


# ---------------------------------------------------------------------------
# Lambda invocation
# ---------------------------------------------------------------------------


def invoke_deployer(
    lambda_client,
    function_name: str,
    target: DeployTarget,
) -> DeployResult:
    """Invoke the deployer Lambda for a single target and parse the response."""
    payload = {
        "repository-name": target.repository,
        "image-tag": target.tag,
        "image-digest": target.digest,
    }

    log.info(
        "\n%s\n"
        "Deploying %s\n"
        "  repository : %s\n"
        "  tag        : %s\n"
        "  digest     : %s\n"
        "  function   : %s\n"
        "%s",
        "=" * 60,
        target.name,
        target.repository,
        target.tag,
        target.digest,
        function_name,
        "=" * 60,
    )

    # Retry transient invocation failures (network errors, throttling).
    # The boto3 client already uses adaptive retry mode for HTTP-level
    # issues; this loop handles higher-level transient failures that
    # escape the SDK retry (e.g. connection reset between attempts).
    resp = None
    for attempt in range(1, LAMBDA_INVOKE_MAX_ATTEMPTS + 1):
        try:
            resp = lambda_client.invoke(
                FunctionName=function_name,
                InvocationType="RequestResponse",
                Payload=json.dumps(payload),
            )
            break
        except (botocore.exceptions.ClientError, botocore.exceptions.BotoCoreError) as exc:
            if attempt < LAMBDA_INVOKE_MAX_ATTEMPTS:
                delay = LAMBDA_INVOKE_RETRY_DELAY * attempt
                log.warning(
                    "  [%s] Attempt %d/%d failed: %s\n  Retrying in %ds ...",
                    target.name,
                    attempt,
                    LAMBDA_INVOKE_MAX_ATTEMPTS,
                    exc,
                    delay,
                )
                time.sleep(delay)
            else:
                return DeployResult(
                    target=target.name,
                    error=f"Lambda invocation failed after {LAMBDA_INVOKE_MAX_ATTEMPTS} attempts: {exc}",
                )

    # Defensive guard: resp should never be None here (the else clause
    # above returns on final failure), but protect against future refactors.
    if resp is None:
        return DeployResult(
            target=target.name,
            error="Lambda invocation returned no response (unexpected code path)",
        )

    # Check for Lambda-level errors (unhandled exception, timeout, etc.)
    if "FunctionError" in resp:
        error_body = resp["Payload"].read().decode()
        return DeployResult(target=target.name, error=f"Lambda error: {error_body}")

    body = json.loads(resp["Payload"].read().decode())

    result = DeployResult(
        target=target.name,
        action=body.get("action", ""),
        task_definition_arn=body.get("taskDefinitionArn", ""),
        cluster=body.get("cluster", ""),
        service=body.get("service", ""),
        service_updated=body.get("serviceUpdated", False),
    )

    status = body.get("statusCode", 0)
    if status != 200:
        result.error = f"Lambda returned status {status}: {body.get('message', '')}"

    lines = [
        f"  action     : {result.action}",
        f"  task def   : {result.task_definition_arn or '(unchanged)'}",
    ]
    if result.service_updated:
        lines.append(f"  service    : {result.service} (update triggered)")
    log.info("\n".join(lines))

    return result


# ---------------------------------------------------------------------------
# ECS wait
# ---------------------------------------------------------------------------


def _poll_service(
    ecs_client, cluster: str, service: str, delay: int, max_attempts: int
) -> tuple[bool, str]:
    """Poll a single ECS service until it reaches a terminal state.

    Prints a status line every *delay* seconds so the Actions log shows
    real-time progress instead of silence.

    Returns ``(ok, message)``:

    - ``(True, ...)``  when rollout completes **or** is still in progress
      when the timeout expires (bake time not yet elapsed — not a failure).
    - ``(False, ...)`` when the rollout fails or an unexpected error occurs.
    """
    timeout = delay * max_attempts
    short = service.rsplit("/", 1)[-1]  # just the service name for log lines

    log.info("\n  --- %s (polling every %ds, timeout %ds) ---", short, delay, timeout)

    for attempt in range(1, max_attempts + 1):
        snap = _describe_primary_deployment(ecs_client, cluster, service)
        elapsed = attempt * delay

        log.info(
            "  [%4ds] %s: state=%s  running=%d/%d  pending=%d  failed=%d",
            elapsed,
            short,
            snap.rollout_state,
            snap.running_count,
            snap.desired_count,
            snap.pending_count,
            snap.failed_tasks,
        )

        if snap.rollout_state == ROLLOUT_COMPLETED:
            log.info("  %s: stable", short)
            return True, "stable"

        if snap.rollout_state == ROLLOUT_FAILED:
            msg = f"FAILED — {snap.rollout_reason}"
            log.error("  %s: %s", short, msg)
            return False, msg

        time.sleep(delay)

    # Timeout — check final state
    snap = _describe_primary_deployment(ecs_client, cluster, service)
    if snap.rollout_state == ROLLOUT_COMPLETED:
        log.info("  %s: stable", short)
        return True, "stable"
    if snap.rollout_state == ROLLOUT_FAILED:
        msg = f"FAILED — {snap.rollout_reason}"
        log.error("  %s: %s", short, msg)
        return False, msg
    if snap.rollout_state == ROLLOUT_IN_PROGRESS:
        msg = "still deploying (bake time not elapsed) — will continue in background"
        log.info("  %s: %s", short, msg)
        return True, msg

    msg = f"timed out (state={snap.rollout_state}) — {snap.rollout_reason}"
    log.warning("  %s: %s", short, msg)
    # Unknown state after timeout — warn but don't fail
    return True, msg


def wait_for_services(ecs_client, results: list[DeployResult]) -> bool:
    """Wait for ECS services to stabilise after deployment.

    Each service is polled independently with verbose progress output.
    When the poll timeout expires (expected for services with long bake
    times), we inspect the PRIMARY deployment's ``rolloutState``:

    - ``COMPLETED``   → stable, success.
    - ``IN_PROGRESS`` → still baking, treat as success (not a failure).
    - ``FAILED``      → circuit breaker triggered or deployment error.
    """
    services_to_wait: list[tuple[str, str]] = []  # (cluster, service)
    for r in results:
        if r.service_updated and r.cluster and r.service:
            services_to_wait.append((r.cluster, r.service))

    if not services_to_wait:
        log.info("\nNo ECS services were updated — nothing to wait for.")
        return True

    timeout = ECS_WAIT_DELAY_SECONDS * ECS_WAIT_MAX_ATTEMPTS
    svc_lines = "\n".join(f"  {c}/{s}" for c, s in services_to_wait)
    log.info(
        "\n%s\n"
        "Waiting for ECS services to stabilise ...\n"
        "%s\n"
        "  poll interval : %ds\n"
        "  max timeout   : %ds per service\n"
        "%s",
        "=" * 60,
        svc_lines,
        ECS_WAIT_DELAY_SECONDS,
        timeout,
        "=" * 60,
    )

    all_ok = True
    with ThreadPoolExecutor(max_workers=len(services_to_wait)) as pool:
        futures = {
            pool.submit(
                _poll_service,
                ecs_client,
                cluster,
                service,
                delay=ECS_WAIT_DELAY_SECONDS,
                max_attempts=ECS_WAIT_MAX_ATTEMPTS,
            ): service
            for cluster, service in services_to_wait
        }
        for future in as_completed(futures):
            service = futures[future]
            try:
                ok, _msg = future.result()
                if not ok:
                    all_ok = False
            except Exception as exc:
                log.error("  %s: unexpected error — %s", service, exc)
                all_ok = False

    return all_ok


# ---------------------------------------------------------------------------
# GitHub Actions helpers
# ---------------------------------------------------------------------------


def github_output(name: str, value: str) -> None:
    """Write a value to $GITHUB_OUTPUT if running in Actions."""
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a") as f:
            f.write(f"{name}={value}\n")


def write_step_summary(summary: DeploySummary) -> None:
    """Append a Markdown deployment report to $GITHUB_STEP_SUMMARY."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return

    lines = ["## Deployment Results", ""]
    lines.append("| Target | Action | Service Updated | Task Definition |")
    lines.append("|--------|--------|-----------------|-----------------|")

    for r in summary.results:
        if r.error:
            action = f"**ERROR**: {r.error}"
        else:
            action = r.action
        svc = "Yes" if r.service_updated else "No"
        td = f"`{r.task_definition_arn.split('/')[-1]}`" if r.task_definition_arn else "-"
        lines.append(f"| {r.target} | {action} | {svc} | {td} |")

    if summary.wait_success is not None:
        lines.append("")
        if summary.wait_success:
            lines.append("ECS services stabilised or are still deploying (no failures detected).")
        else:
            lines.append("**ECS deployment FAILED** — one or more services rolled back.")

    lines.append("")
    with open(path, "a") as f:
        f.write("\n".join(lines))


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Deploy the ingestion image to ECS via the deployer Lambda")
    p.add_argument("--region", required=True, help="AWS region")
    p.add_argument("--lambda-function", required=True, help="Deployer Lambda name")
    p.add_argument("--tag", required=True, help="Image tag that was pushed")
    p.add_argument("--repository", required=True, help="ECR repo name for the ingestion image")
    p.add_argument("--digest", default="", help="Image digest (skips the ECR lookup when provided)")
    p.add_argument(
        "--wait",
        action="store_true",
        help="Wait for the ECS service to stabilise after deployment",
    )
    return p.parse_args(argv)


def build_target(args: argparse.Namespace) -> DeployTarget:
    """Build the deploy target from CLI arguments."""
    return DeployTarget(name="ingestion", repository=args.repository, tag=args.tag, digest=args.digest)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    # Adaptive retry mode gives the Lambda client more resilient behaviour
    # for transient HTTP errors and throttling.
    retry_config = botocore.config.Config(retries={"max_attempts": 3, "mode": "adaptive"})

    ecr = boto3.client("ecr", region_name=args.region)
    lam = boto3.client("lambda", region_name=args.region, config=retry_config)
    ecs = boto3.client("ecs", region_name=args.region)

    target = build_target(args)

    # --- Step 1: Resolve the image digest ---
    # Prefer the digest passed from the build job (avoids a TOCTOU race where
    # the ECR tag is overwritten between the push and deploy jobs).  Fall
    # back to an ECR query only when a digest was not provided.
    digest_source = "build"
    if not target.digest:
        log.info("\nFetching image digest from ECR ...")
        target.digest = get_image_digest(ecr, target.repository, target.tag)
        digest_source = "ecr"
    log.info("\nImage digest:\n  %s:%s -> %s  (%s)", target.repository, target.tag, target.digest, digest_source)

    # Fail fast on a missing digest — sending an empty digest to the Lambda
    # would construct a broken image URI (e.g. "repo@") and either silently
    # register a bad task definition or fail with a confusing error.
    if not target.digest:
        log.error("ERROR: No digest resolved for %s (%s:%s)", target.name, target.repository, target.tag)
        return 1

    # --- Step 2: Invoke the Lambda ---
    summary = DeploySummary()
    result = invoke_deployer(lam, args.lambda_function, target)
    summary.results.append(result)
    if not result.ok:
        log.error("\nERROR deploying %s: %s", result.target, result.error)

    # --- Step 3: Wait for the ECS service (if requested) ---
    if args.wait and result.ok:
        summary.wait_success = wait_for_services(ecs, [result])

    # --- Step 4: Report ---
    write_step_summary(summary)
    github_output("deploy_status", "success" if summary.all_ok else "failure")

    if summary.all_ok:
        log.info("\nDeployment succeeded.")
        return 0
    else:
        log.error("\nDeployment failed.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
