import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

DEPLOY_SCRIPT_PATH = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "deploy.py"


def load_deploy_module():
    spec = importlib.util.spec_from_file_location("ci_deploy_script", DEPLOY_SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


deploy = load_deploy_module()

BASE_ARGUMENTS = ["--region", "us-west-2", "--lambda-function", "dev-example-deployer", "--tag", "edge",
                  "--repository", "example/ingestion"]


class RecordingLambdaClient:
    def __init__(self, response_body):
        self.response_body = response_body
        self.invocations = []

    def invoke(self, **invocation):
        self.invocations.append(invocation)
        return {"Payload": io.BytesIO(json.dumps(self.response_body).encode())}


class EmptyEcrClient:
    def describe_images(self, **_):
        return {"imageDetails": []}


def test_invoke_deployer_sends_payload():
    lambda_client = RecordingLambdaClient({"statusCode": 200, "action": "updated", "serviceUpdated": True,
                                           "cluster": "example-cluster", "service": "example-service"})
    target = deploy.DeployTarget(name="ingestion", repository="example/ingestion", tag="edge", digest="sha256:0123")

    result = deploy.invoke_deployer(lambda_client, "dev-example-deployer", target)

    assert result.ok and result.service_updated and result.service == "example-service"
    assert json.loads(lambda_client.invocations[0]["Payload"]) == {
        "repository-name": "example/ingestion", "image-tag": "edge", "image-digest": "sha256:0123"}


def test_main_fails_when_ecr_has_no_digest(monkeypatch):
    clients = {"ecr": EmptyEcrClient(), "lambda": RecordingLambdaClient({}), "ecs": object()}
    monkeypatch.setattr(deploy.boto3, "client", lambda service_name, **_: clients[service_name])

    with pytest.raises(RuntimeError, match="No image found for example/ingestion:edge"):
        deploy.main(BASE_ARGUMENTS)
    assert clients["lambda"].invocations == []
