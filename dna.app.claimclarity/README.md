# ClaimClarity

A chat agent that answers questions about a clinical lab's claims (837P), remittances (835) and status reports (277).

## Start the server

```sh
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
cd web && npm ci && cd ..
```

Log in to AWS, then start the API for one customer (`labcorp`, `brli` or `soniccpl`). There is no sign-in until CAS.

```sh
aws sso login --profile apiservice
CLAIMCLARITY_API_ALLOW_PAID_API=i-understand-this-calls-a-paid-model-api \
AWS_PROFILE=apiservice AWS_EC2_METADATA_DISABLED=true \
python -m api.server --state-dir ~/claimclarity-state --customer soniccpl --port 8787
```

Start the web app in a second terminal (http://localhost:5173):

```sh
cd web && npm run dev
```

For synthetic data instead of S3, unzip `claimclarity-mock-data.zip` so `mock-data/bench/4ae0001be5a8/meta.json` exists,
then pass `--customer mock --mock-snapshot-dir mock-data/bench/4ae0001be5a8`.

## CI/CD

GitHub Actions build the ingestion image (`ingestion/task/Dockerfile`), push it to ECR and deploy it through the
deployer Lambda, which points the ECS service's task definition at the new image and restarts the service. The flow
follows dna.app.agentflow's:

| Workflow | Runs on | Does |
|---|---|---|
| `build-push-ingestion-image.yml` | merge to `main` touching `ingestion/**` or `.github/scripts/deploy.py`; manual; called by the release workflows | Builds and pushes `edge` + short SHA (dev) or `vX.Y.Z` + `latest` + SHA (prod), then calls `deploy.yml`. A merged PR labelled `no-deploy-dev` builds and pushes without deploying |
| `deploy.yml` | called after a build; manual (`gh workflow run deploy.yml -f tag=<tag> -f environment=dev`) | Runs `.github/scripts/deploy.py`: invokes the Lambda with the image's repository, tag and digest, then waits for the service to stabilise |
| `cut-release.yml` | manual (minor or major) | Bumps `pyproject.toml`, tags `vX.Y.Z` on `main`, creates `release/vX.Y` and a GitHub Release, builds and deploys prod |
| `hotfix-release.yml` | PR merged into `release/v*` | Bumps the patch version, tags and releases it, builds and deploys prod, opens a backport PR to `main` |

Each GitHub environment (`dev`, `prod`) needs the variables `AWS_REGION`, `AWS_ACCOUNT_ID`,
`CLAIM_CLARITY_INGESTION_REPOSITORY_NAME` and `DEPLOY_LAMBDA_NAME`, and the secrets `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`.
The deploy script's test: `.venv/bin/python -m pytest -q tests/test_deploy_script.py`.
