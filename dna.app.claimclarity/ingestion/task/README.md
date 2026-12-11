```sh
docker build -f ingestion/task/Dockerfile -t claimclarity-ingestion .
docker run claimclarity-ingestion                  # the image's default CMD is --config ingestion/task/config.labcorp.yaml
```

| Key | Default | Meaning |
|---|---|---|
| `queue_url` | required | SQS queue that receives the source objects' EventBridge `Object Created` events (S3 notifications, SNS-wrapped versions of either, and `{s3_uri, ...}` messages are also accepted). Filter the rule or notification to exactly the two `input/` prefixes, and give the queue a redrive policy to a dead-letter queue |
| `bucket` | `xifin-dl-curated-dev` | Source bucket name. Queue messages may name only `s3://<bucket>/<org_alias>/ai_remits/input/` (835s) and `s3://<bucket>/<org_alias>/ai_submissions/input/` (837s) |
| `org_alias` | `lcaaiappeals` | The uploads' top-level folder in `bucket`. PARSED files move to `<org_alias>/<ai_remits\|ai_submissions>/processed/` and REJECTED files to `.../rejections/`, as `<name>.<sha256>` |
| `silver_uri` | `s3://xifin-dl-curated-dev/next_best_action/claimclarity_duckdb/LABCORP/silver/` | Lake root holding the Parquet output and `_manifest.json` |
| `customer_code` | `LABCORP` | Customer the lake belongs to: the manifest's `customer` and `edi.source_file.tenant_code`. A manifest of another customer is refused |
| `accept_277` | `false` | Parse 277 X212/X214 files into the `a277.*` tables (`schema/02_a277_schema.sql`). Unset, a 277 is REJECTED, as LABCORP's are. `jobs/load_silver.py` sets it |
| `accept_hl7` | `false` | Parse HL7 v2 batch files (BAR / DFT / ORM messages between FHS/BHS and BTS/FTS) into the `hl7.*` tables (`schema/03_hl7_schema.sql`). Unset, an HL7 file is REJECTED. `jobs/load_silver.py --accept-hl7` sets it |
| `ephemeral_directory` | `/tmp/claimclarity-ingestion` | Local directory for raw downloads, staged units and slots |
| `parser_processes` | `4` | Parser processes |
| `download_threads` | `4` | Concurrent S3 downloads |
| `disk_cap_bytes` | `107374182400` (100 GiB) | Downloads pause while the ephemeral directory is above this; at least 2 × `slot_size_limit_bytes` |
| `unit_max_age_seconds` | `300` | Seconds before a filling unit is closed |
| `slot_size_limit_bytes` | `5368709120` (5 GiB) | On-disk size at which a slot is exported |
| `slot_idle_export_seconds` | `300` | Seconds without new units before a partial slot is exported |
| `slot_max_age_seconds` | `1800` | Seconds after a slot's first file before it is exported even if files keep arriving; below 43200 − `visibility_timeout_seconds` |
| `visibility_timeout_seconds` | `900` | SQS visibility timeout renewed for in-flight messages |
| `exit_when_idle_seconds` | `null` | Stop after this many idle seconds; unset or `null` runs until stopped |
| `archive_raw_files` | `true` | Move committed raw files to the processed or rejected prefix (copy, then delete the source) |
| `archive_threads` | `2` | Background moves, fed by commits |

## Backfill

Objects uploaded before the EventBridge rule existed never reach the queue. `ingestion.task.backfill_queue` lists both
`input/` prefixes (paginated) and sends one EventBridge `Object Created` message per object, 10 per `SendMessageBatch`:

```sh
python -m ingestion.task.backfill_queue [--dry-run] [--bucket B] [--org-alias A] [--queue-url U]
```

Bucket, org alias and queue URL come from the same settings as the task (`BUCKET`, `ORG_ALIAS`, `QUEUE_URL`; production
sets `BUCKET=xifin-dl-curated-prod`), so both always use the same prefixes. A flag overrides its variable. `--dry-run`
counts the objects and sends nothing. Run it in ECS from this image in a separate task definition whose container `entryPoint` is
`["python", "-m", "ingestion.task.backfill_queue"]` (a run-time `command` override cannot replace the image's
ENTRYPOINT, which starts the ingestion task; `command` may hold `--dry-run` or flags). A rerun sends every object again; the task skips keys it has recorded.
The task role needs `s3:ListBucket` on the bucket and `sqs:SendMessage` on the queue.
