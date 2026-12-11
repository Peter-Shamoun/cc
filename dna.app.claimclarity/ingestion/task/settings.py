"""Validated YAML configuration; an environment variable named like a field (any case) overrides its YAML value."""
from pathlib import Path
from urllib.parse import urlparse

import re

import yaml
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

AWS_REGION = "us-west-2"
CUSTOMER_CODE = "LABCORP"   # customer_code's default. The lake contract: manifest "customer" and
                            # edi.source_file.tenant_code (AgentFlow checks)
SOURCE_SYSTEM = "s3:lcaaiappeals"   # edi.source_file.source_system, as jobs/edi_load.py writes it for LABCORP
LABCORP_BUCKET = "s3://xifin-dl-curated-dev/"
SQS_MAX_VISIBILITY_SECONDS = 43200   # SQS never keeps a received message hidden longer than 12 h
# The IT upload script's layout: s3://<bucket>/<org_alias>/<ai_remits|ai_submissions>/<input|processed|rejections>/
SOURCE_FOLDERS = ("ai_remits", "ai_submissions")   # 835s, 837s


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="forbid", frozen=True, case_sensitive=False)
    silver_uri: str = f"{LABCORP_BUCKET}next_best_action/claimclarity_duckdb/LABCORP/silver/"
    bucket: str = "xifin-dl-curated-dev"   # the source bucket; archive moves stay in it
    org_alias: str = "lcaaiappeals"        # the uploads' top-level folder in bucket
    queue_url: str
    customer_code: str = CUSTOMER_CODE     # whose lake silver_uri is; a manifest of another customer is refused
    accept_277: bool = False               # parse 277 X212/X214 into a277.*; unset, a 277 is REJECTED (LABCORP)
    accept_hl7: bool = False               # parse HL7 v2 batch files into hl7.*; unset, an HL7 file is REJECTED
    ephemeral_directory: Path = Path("/tmp/claimclarity-ingestion")
    parser_processes: int = Field(default=4, ge=1)
    download_threads: int = Field(default=4, ge=1)
    disk_cap_bytes: int = Field(default=100 * 1024**3, ge=1)  # downloaders wait while ephemeral use is above it
    unit_max_age_seconds: float = Field(default=300.0, gt=0)
    slot_size_limit_bytes: int = Field(default=5 * 1024**3, ge=1)  # a slot is exported at this size on disk
    slot_idle_export_seconds: float = Field(default=300.0, gt=0)
    slot_max_age_seconds: float = Field(default=1800.0, gt=0)  # a partial slot is exported this long after its first file
    visibility_timeout_seconds: int = Field(default=900, ge=30, le=43200)
    exit_when_idle_seconds: float | None = Field(default=None, gt=0)   # None: run until stopped
    # Archive (archive.py): once committed, a raw file moves from its source prefix to its processed or rejected prefix
    archive_raw_files: bool = True
    archive_threads: int = Field(default=2, ge=1)

    def _prefixes(self, stage: str) -> list[str]:
        return [f"s3://{self.bucket}/{self.org_alias}/{folder}/{stage}/" for folder in SOURCE_FOLDERS]

    # Paired by position: source_prefixes[i] archives to processed_prefixes[i] or rejected_prefixes[i]
    @property
    def source_prefixes(self) -> list[str]:
        return self._prefixes("input")

    @property
    def processed_prefixes(self) -> list[str]:
        return self._prefixes("processed")

    @property
    def rejected_prefixes(self) -> list[str]:
        return self._prefixes("rejections")

    @model_validator(mode="after")
    def validate_paths(self):
        if not re.fullmatch(r"[A-Z][A-Z0-9]{1,39}", self.customer_code):
            raise ValueError("customer_code must be an upper-case customer name such as LABCORP")
        if not self.bucket or self.bucket != self.bucket.strip() or any(char in self.bucket for char in "/:?#"):
            raise ValueError("bucket must be a bucket name, not a URI")
        if (not self.org_alias or self.org_alias != self.org_alias.strip() or self.org_alias in (".", "..")
                or any(char in self.org_alias for char in "/:?#")):
            raise ValueError("org_alias must be one folder name")
        archive_prefixes = [*self.processed_prefixes, *self.rejected_prefixes]
        for uri in [self.silver_uri, *self.source_prefixes, *archive_prefixes]:
            parsed = urlparse(uri)
            if parsed.scheme != "s3" or not parsed.netloc or not parsed.path.strip("/"):
                raise ValueError("S3 URIs must contain a bucket and a nonempty key/prefix")
            if not uri.endswith("/"):
                raise ValueError("silver_uri and every prefix must end in /")
        if not self.silver_uri.endswith("/silver/"):
            raise ValueError("silver_uri must be a lake's silver/ folder (chunk tags are reserved beside it)")
        if not self.queue_url.startswith("https://"):
            raise ValueError("queue_url must be an HTTPS SQS queue URL")
        for prefix in self.source_prefixes:
            if self.silver_uri.startswith(prefix) or prefix.startswith(self.silver_uri):
                raise ValueError("source and silver prefixes must be disjoint")
        if self.archive_raw_files:
            for archive_prefix in archive_prefixes:
                for other in [self.silver_uri, *self.source_prefixes]:
                    if archive_prefix.startswith(other) or other.startswith(archive_prefix):
                        raise ValueError("archive prefixes must be disjoint from source and silver prefixes")
        if self.slot_max_age_seconds >= SQS_MAX_VISIBILITY_SECONDS - self.visibility_timeout_seconds:
            raise ValueError("slot_max_age_seconds must leave the SQS 12 h visibility limit minus one timeout")
        if self.disk_cap_bytes < 2 * self.slot_size_limit_bytes:
            raise ValueError("disk cap must fit two full slots")
        return self

    @classmethod
    def settings_customise_sources(cls, settings_cls: type[BaseSettings], init_settings: PydanticBaseSettingsSource,
                                   env_settings: PydanticBaseSettingsSource, dotenv_settings: PydanticBaseSettingsSource,
                                   file_secret_settings: PydanticBaseSettingsSource):
        """Environment variables (QUEUE_URL, SILVER_URI, ...) win over the constructor's (the YAML's) values."""
        return env_settings, init_settings


def load_settings(path: str | Path) -> Settings:
    return Settings(**(yaml.safe_load(Path(path).read_text()) or {}))
