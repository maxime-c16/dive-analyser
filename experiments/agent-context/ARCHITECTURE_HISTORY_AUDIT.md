# Architecture and historical claim audit

Document and evidence baseline: `d94d7a166ae7799cf4772e34c3322976439da2f4`. The ledger covers the 44 architecture/spec files and 97 records in the original inventory, plus 112 research and historical-reference files and 63 other Markdown docs. Dedicated agent instructions and skill definitions were covered in the first audit.

## Dispositions and evidence

The ledger assigns a disposition to 42,503 source units. It indexes prose sentences and semicolon-delimited clauses, list items, table rows, headings and fenced examples. A location can contain multiple claims, distinguished by ordinal. See [the file summary](claim-file-summary.tsv) for coverage and [the source adjudications](adjudications.json) for the claim excerpts, reasons and pinned evidence ranges.

| Disposition class | Units |
| --- | ---: |
| Restates code or types | 10 |
| Mechanically enforceable | 585 |
| Judgment, decisions or historical context | 41,908 |

Of those units, 88 received direct adjudication against source, test assertions, or captured artifacts. A further 3,216 resolve to a local path, code symbol, test identifier or Git object. The remaining 39,199 lack a resolved direct reference or are contextual units such as headings, prose and examples. Reference resolution verifies availability. It does not establish claim truth, coverage, a past deployment outcome, or present-day fleet state. This is a conservative disposition ledger, with direct verification marked separately from automatic classification.

The 88 direct decisions include ten duplicate assertions, 34 claims with an existing executable check, one enforcement gap, ten claims requiring qualification, 21 stale-as-current statements retained as historical evidence, and 12 operator or product decisions and historical measurements worth retaining. The ledger records candidates for removal; it preserves historical records and operating procedures.

## Findings at the audited revision

The follow-up added the verified PROD count comparison and updated the
backup, review, authentication, and deployment documentation. The findings
below describe the pinned baseline.

- **Backup restore coverage was overstated.** The script checked table counts and compared restored and source ownership-chain counts. It only printed the restored verified PROD replica count. The document also called port 55432 random, while the script used it as a configurable default. [Backup contract](../../docs/architecture/BACKUP_AND_RETENTION_V1.md#4-restore-validation) · [Restore code](../../ops/postgres-restore-test.sh#L93)
- **The automatic-review spec combines incompatible generations of the API.** Attributed public dives without an owner binding can participate, configured stack sizes can exceed three, and the same reviewer cannot vote twice on one dive through different circuits. The spec’s opening eligibility claim, cap and independent-vote claim should be replaced by the behavior covered in current tests. [Spec](../../docs/features/AUTOMATIC_REVIEWS.md) · [Selection tests](../../backend/tests/test_matchmaking.py#L190) · [Voting circuit tests](../../backend/tests/test_dive_evaluation.py#L95)
- **The old Mac architecture describes an unauthenticated frontend and a future JWT scheme.** Current browser sessions use opaque tokens hashed at rest, and private access remains authorization-scoped. The sync socket route also has a `/sync` suffix. The architecture text documents a previous stage rather than a live access contract. [Mac architecture](../../mac-agent/docs/ARCHITECTURE.md#security-model) · [Session tests](../../backend/tests/test_p5_auth_playback.py#L313) · [Sync route](../../backend/app/api/v1/ws_sync.py#L42)
- **The external-access and repository maps contain dated topology.** The P9 LAN-only and Cloudflare decisions are useful history. The deployed ingress design is documented under Tailscale Funnel, and GitHub master owns code authority. The server checkout is an operational target. [P9 audit](../../docs/architecture/EXTERNAL_ACCESS_V1.md#1-fresh-topology-audit-2026-09-10) · [Funnel runbook](../../ops/tailscale/README.md) · [Repo workflow](../../docs/REPO_WORKFLOW.md)
- **Several maintenance assertions already have executable owners.** The ingest success path and terminal states repeat the enum and `NEXT_STATE` mapping. The backup format, encryption and readability gate repeat the backup commands. The Layer 2 metric inventory repeats its registry. The restart cases, storage integrity checks and non-destructive dry-run boundary have dedicated tests. [Ingest states](../../mac-agent/src/ingest/states.py#L19) · [Backup code](../../ops/postgres-backup.sh#L51) · [Metric registry](../../backend/app/data/metric_registry.yaml#L21) · [Dry-run check](../../backend/tests/test_p9_production_readiness.py#L484)

## Historical evidence retained

The recorded October DNS ranges recompute from both five-sample captures. The 176-job rollout count and four rounded timing quantiles match the stored cohort. The Lot 2 desktop and mobile results match the fixture data with the same injected media delay. Keep the date, population and metric beside these figures. They answer what happened in those runs rather than predicting current performance. [DNS and rollout record](../../docs/reviews/media-playback/rollout-2026-10-20.md#measurements-and-limits) · [Lot 2 raw summary](../../docs/audits/media-startup-opus/lot2-browser-summary.json)

Referenced private recordings, missing historical artifacts, provider configuration, backups actually present on hosts, and past deployment and browser outcomes require their original evidence. The 358 rows with unresolved local locators include private and fixture-only paths as well as documentation references. Retain the report or rationale and treat its operational assertion as unverified when the underlying proof is unavailable.

## Reproduce

From the repository root:

```bash
python3 experiments/agent-context/audit_claims.py d94d7a16 \
  --adjudications experiments/agent-context/adjudications.json \
  --file-summary experiments/agent-context/claim-file-summary.tsv \
  > /tmp/dive-claim-ledger.tsv
```

The verifier aborts if a reviewed excerpt becomes ambiguous or its pinned evidence no longer matches. It does not need live hosts, provider credentials or historical browser assets. Thirteen isolated backend tests passed for the disputed automatic-review and auth behavior and the existing retention/dry-run coverage. Extraction smoke checks, file coverage, row uniqueness and whitespace checks passed.
