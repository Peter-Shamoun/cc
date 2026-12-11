# LabCorp SQS-to-Parquet ingestion task image. Build from the repository root:
#   docker build -f ingestion/task/Dockerfile -t claimclarity-ingestion .
# Dockerfile.dockerignore (beside this file) limits the build context to ingestion/.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY ingestion/task/requirements.txt ingestion/task/requirements.txt
RUN pip install -r ingestion/task/requirements.txt
COPY ingestion/ ingestion/

# Runs unprivileged; ephemeral_directory (/tmp/claimclarity-ingestion) is on the task's ephemeral storage.
RUN useradd --system --uid 10001 ingestion
USER ingestion

# Exec form, so Python is PID 1 and receives ECS's SIGTERM. The default CMD runs the LabCorp deployment's config;
# override it to point at another (config.yaml is only an example with synthetic paths).
# On SIGTERM the task joins its workers (30 s), drains the archive (20 s) and commits the last archive markers:
# set the container's stopTimeout to 120 s (the ECS maximum).
ENTRYPOINT ["python", "-m", "ingestion.task.ingestion_task"]
CMD ["--config", "ingestion/task/config.labcorp.yaml"]
