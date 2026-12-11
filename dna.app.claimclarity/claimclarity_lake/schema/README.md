# ClaimClarity — lossless EDI schema and gold layer

| File | What it is |
|---|---|
| `../../ingestion/task/schema/` | The silver DDL (DuckDB/Parquet): `01` provenance, segment spine, envelopes, shared children, 837P and 835; `02` 277 X212/X214 loops; `03` HL7 v2 |
| `../../jobs/build_gold.py` | Builds the gold layer (`gold/`) from silver: row-level tables in three families (835/837, 277, HL7) |
| `../../jobs/gold_context.md` | The gold schema and query rules the agent reads, rendered for the families a lake holds |

## Layers

- **Silver** is the lossless layer in `ingestion/task/schema/`, one Parquet table per segment table.
- **Gold** is `gold/`, one row per segment event, nothing merged or netted, in families a lake holds or not: 835/837 (`payment_835`, `claim_835`, `line_835`, `adjustment_835`, `claim_837`, `line_837`), 277 (`status_277`) and HL7 (`message_hl7`, `charge_hl7`, `diagnosis_hl7`, `insurance_hl7`). `gold/_manifest.json` lists the live parts of each table by `received_month`; readers take the table and part lists from it (`claimclarity_lake/real_lake.py`).
- **The agent reads gold first.** It queries `gold.*` by default and reaches the PHI-stripped `lossless.*` projections of silver only by escalating with a stated reason (`analyzer/sql_guard.py`, `claimclarity_lake/semantic_layer.py`).

## Design decisions

1. **Two-level losslessness.** `edi.segment` locates every segment in the immutable bronze object (`byte_offset`, `byte_length`), so files are reproducible byte-for-byte from bronze; typed tables are lossless at the element level and every row points back to its `seg_ord`. Low-volume segments (PWK, CR*, CN1, HCP, MEA…) land in `edi.misc_segment` instead of 15 more tables.
2. **Shared children** (`entity`, `reference`, `date_time`, `amount`, `contact`, `adjustment`) keyed by `owner_uid + owner_table`. CAS is exploded to one row per triplet.
3. **Tenant isolation is physical** (bucket/prefix per customer); no tenant column on data tables.
4. **A PCN is not a key.** One CLM01/CLP01 legitimately appears many times: resubmissions (frequency 7/8), secondary payers, and reversal/correction pairs. Hence deterministic `file_id:seg_ord` surrogate keys.
5. **Silver escalation is PHI-minimized**: `lossless.*` drops names, member ids, birth dates, addresses and bank accounts.

## 277 silver

`a277.hl` stores one hierarchy level, `a277.claim_report` one claim report/trace loop,
`a277.service_line_report` one SVC and `a277.status` one STC01/10/11 composite triple.
Implementation identity remains on the transaction and report. X214 claim reports use PT; X212 uses subscriber
22 or dependent 23. Unresolved HL02 parents remain raw values with nullable resolved parent IDs.
Row IDs are file/segment positions; status IDs also include the composite position. Business identifiers are attributes.
Shared entities/references/dates/amounts keep their owner-table identity. Complete TRN/SVC/STC elements and QTY
are retained; escalation removes raw element arrays and patient entities/identifiers.

Published public X12 descriptions are in `data/x12_claim_status_category.csv` and `data/x12_claim_status.csv`.
