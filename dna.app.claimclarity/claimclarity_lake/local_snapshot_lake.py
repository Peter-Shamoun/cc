from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .session import LakeViews


class SnapshotNotReadable(RuntimeError):
    pass


@dataclass
class LocalSnapshotLake:
    snapshot_dir: Path
    customer: str | None = None

    def __post_init__(self):
        self.snapshot_dir = Path(self.snapshot_dir).resolve()
        meta_path = self.snapshot_dir / "meta.json"
        if not meta_path.is_file():
            raise SnapshotNotReadable(f"{meta_path} does not exist: not a lake snapshot directory")
        self.meta = json.loads(meta_path.read_text())
        self.customer = self.customer or self.meta["customer"]

    def relation_file(self, relation: str) -> Path:
        path = self.snapshot_dir / "data" / relation.split(".")[0] / f"{relation}.parquet"
        if not path.is_file():
            raise SnapshotNotReadable(f"{path} does not exist")
        return path

    def session_views(self, escalate: bool) -> LakeViews:
        schemas = ("gold", "lossless") if escalate else ("gold",)
        relations = [relation for relation in self.meta["relations"] if relation.split(".")[0] in schemas]
        sql_by_relation = {relation: f"SELECT * FROM read_parquet('{self.relation_file(relation)}')"
                           for relation in relations}
        return LakeViews(version=str(self.meta.get("gold_version", "")), view_sql_by_relation=sql_by_relation,
                         allowed_prefixes=[f"{self.snapshot_dir / 'data' / schema}/" for schema in schemas],
                         secret_sql=None)
