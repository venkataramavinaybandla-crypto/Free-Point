<div align="center">
  <img src="assets/logo.svg" alt="Free Point koala logo" width="110" />
  <br />
  <img src="assets/title.svg" alt="Free Point — Legs included. Dignity sold separately." width="70%" />
  <p><strong>Give any model hands.</strong></p>
  <p>Free Point is an agent harness as a service: get an API key, connect any OpenAI-compatible model, and let the harness give it tools through MCP servers.</p>
</div>

<p align="center"><img src="assets/divider.svg" alt="Section divider" /></p>

## What it is

Large language models can talk; on their own, they cannot safely touch your repositories, inbox, or sandboxed analyzers. Free Point sits between your client and any OpenAI-compatible model endpoint (or a built-in mock provider for offline runs), exposing bounded tools over authenticated Model Context Protocol (MCP) servers.

You sign up with email and password, mint an `fp_<prefix>_<secret>` API key, optionally store your model URL and bearer token, and submit jobs. The harness handles rate limits, SSRF checks, strict JSON-schema tool validation, taint tracking, and human-in-the-loop approvals for writes.

<p align="center"><img src="assets/divider.svg" alt="Section divider" /></p>

## How a job travels

<p align="center">
  <img src="assets/flow.svg" alt="How a job travels through Free Point" />
</p>

A client submits `POST /v1/jobs` with a `Bearer` API key, where FastAPI validates the request, enforces per-key rate limits, daily quotas, idempotency, and the global daily job cap, saves the job as `QUEUED`, pushes its ID onto the queue, and returns `202 Accepted` immediately. Background worker tasks (`WORKER_CONCURRENCY`) pop queued job IDs, build a tenant-scoped tool registry, and run the bounded agent loop (`max_steps=6`, `wall_cap_seconds=120`) against your OpenAI-compatible model with temperature `0.0` and flat JSON-schema enforcement. Every tool call is checked against the job's declared allowlist and JSON schema, forwarded to a private MCP server with HMAC-signed tenant headers (`X-FP-Signature`), and wrapped in `<untrusted_tool_output>` delimiters before returning to the model.

<p align="center"><img src="assets/divider.svg" alt="Section divider" /></p>

## Life of a job

<p align="center">
  <img src="assets/lifecycle.svg" alt="Free Point job state machine lifecycle" />
</p>

Every job enters as `QUEUED`, transitions to `RUNNING` when a worker picks it up, and finishes in `COMPLETED`, `FAILED`, or `TIMED_OUT` for read-only or reasoning tasks. When the model calls `create_draft_pr`, the agent loop never writes to GitHub directly—it computes a SHA-256 payload hash, writes a single-use pending approval record, and parks the job at `AWAITING_APPROVAL`. Once a human approves in the web UI (or declines, moving it to `REJECTED`), the job moves through `APPROVED` and `EXECUTING` while the execute consumer (`run_execute_consumer`) verifies the hash and creates the draft PR.

<p align="center"><img src="assets/divider.svg" alt="Section divider" /></p>

## Tools

| Tool | What it can do | What it can never do | Status |
|---|---|---|---|
| `echo`, `utc_time` | Echo a test string or return the current UTC timestamp | Touch the network, filesystem, or external APIs | `built` |
| `github_list_files`, `github_read_file` | List files and read file contents in allowlisted GitHub repositories | Access non-allowlisted repos, mutate files, or read the user's GitHub token | `built` |
| `create_draft_pr` | Prepare a `freepoint/<job_id>` branch and `.freepoint/patches/<job_id>.patch` draft PR artifact for human review | Merge PRs, write to `main`/`master`, open non-draft PRs, or execute without human approval | `built` |
| `rag_ingest_text`, `rag_query` | Chunk, embed, and query per-tenant text indexes (S3 + DynamoDB in AWS, in-memory locally) | Read another tenant's index or execute ingested text as instructions | `built` |
| `gmail_list_recent`, `gmail_summarize_email` | List up to 10 recent message metadata entries and fetch/strip HTML up to 2,000 characters | Send, delete, or modify mail, or expose OAuth refresh tokens to the model | `partial` |
| `rae_analyze_binary`, `rae_analyze_repo`, `rae_get_chunk` | Static-analyze S3 binaries or shallow-cloned HTTPS repos (`--depth 1`, hooks off) inside a `--network none` sandbox and return 3,500-char chunks | Execute analyzed binaries/repos, reach the network from the sandbox, or unpack zip-slip/symlink bombs | `built` |

<p align="center"><img src="assets/divider.svg" alt="Section divider" /></p>

## Safety model

**Policy lives in code, not in the prompt.**

| Control | Implementation in code |
|---|---|
| **Hashed credentials** | Passwords use `argon2id` with constant-time verification (`hmac.compare_digest`); API keys (`fp_<prefix>_<secret>`) and session IDs are SHA-256 hashed before storage. |
| **Rate limits, quotas & cost guard** | Per-key fixed-window `RATE_LIMIT_PER_MINUTE` (default `60`) and `DAILY_QUOTA` (default `1000`), plus a cross-tenant `GLOBAL_DAILY_JOB_CAP` (default `200`, returning `503` with `Retry-After`). |
| **SSRF guard** | `SSRFValidator` and `create_safe_client` block loopback, private, link-local (`169.254.0.0/16`), and reserved IPv4/IPv6 ranges on every user-supplied `model_url`. |
| **KMS envelope encryption** | Stored user secrets (`model_url`, `model_bearer_token`, GitHub/Google tokens) are encrypted with AES-GCM data keys bound to `user_id` and `tool` AAD via AWS KMS (or `LocalKeyProvider` locally). |
| **Hash-bound single-use approvals** | `create_draft_pr` binds `user_id`, `job_id`, `repo`, `base`, `head`, `title`, `body`, and `diff` with SHA-256; `execute_draft_pr` verifies the hash and single-use flag and only opens draft PRs. |
| **Taint flag in audit log** | Tool outputs are wrapped in `<untrusted_tool_output>` tags, `job.tainted` flips to `True` on the first tool call, and audit events log `tainted_by_untrusted_source` with secrets redacted. |
| **Signed internal MCP calls** | Every `/mcp` request carries `X-FP-Signature` HMAC over tenant, job, timestamp, allowlist, and token headers using `INTERNAL_MCP_SECRET` with a 90-second replay window. |

<p align="center"><img src="assets/divider.svg" alt="Section divider" /></p>

## AWS architecture

All AWS resources are defined in `infra/main/*.tf` (with remote state/lock bootstrap in `infra/bootstrap/`):

| Layer | Resources in `infra/main/` |
|---|---|
| **Network** | Custom VPC (`10.20.0.0/16`) across 2 AZs with 2 public and 2 private subnets, Internet Gateway, a `t3.nano` AL2023 NAT instance for private egress, and S3 + DynamoDB VPC gateway endpoints. |
| **Ingress & Compute** | Internet-facing ALB with ACM TLS 1.2+ certificate and HTTP-to-HTTPS redirect, fronting an EC2 Auto Scaling Group (`t3.medium`, `min_size=1`, `max_size=var.asg_max`) pulling `app` and `rae` images from ECR, plus a dedicated RAE ASG (`t3.small`). |
| **Queues & Storage** | SQS queues (`jobs`, `rae`) with dead-letter queues (`jobs_dlq`, `rae_dlq`); 10 DynamoDB tables (`jobs`, `idempotency`, `users`, `invites`, `sessions`, `api_keys`, `usage_counters`, `global_job_counters`, `approvals`, `user_secrets`) plus `rag_pointers`; S3 buckets for RAE artifacts/results and RAG indexes. |
| **Security & Observability** | Customer-managed KMS key (`cmk`), least-privilege IAM roles/instance profiles (`app_instance_role`, `rae_instance_role`), security groups, CloudWatch log groups, and DLQ/ALB 5xx alarms. |

> `ngrok` (if used to expose a local model server such as Ollama during development) is a local dev bridge only and is not part of the architecture.

<p align="center"><img src="assets/divider.svg" alt="Section divider" /></p>

## Run it locally

### Option A: Direct from source (`STORE_BACKEND=memory`)

In PowerShell:

```powershell
$env:STORE_BACKEND = "memory"
$env:LLM_PROVIDER = "mock"
$env:DEV_ALLOW_INSECURE_LOCAL = "true"
$env:INTERNAL_MCP_SECRET = "local-dev-mcp-secret-32-chars-long-minimum"
uvicorn harness.app.main:app --host 0.0.0.0 --port 8000
```

### Option B: Docker Compose (harness + 4 MCP servers)

```powershell
./scripts/demo_up.ps1 -Build
```

Or with Docker Compose directly:

```bash
export INTERNAL_MCP_SECRET="local-dev-mcp-secret-32-chars-long-minimum"
docker compose up --build
```

### Demo client & tests

```bash
python scripts/demo_client.py
```

```bash
pytest
ruff check .
```

<p align="center"><img src="assets/divider.svg" alt="Section divider" /></p>

## API quick start

Set `FP_API_KEY` from the web dashboard (`/dashboard`) or `POST /keys`, then submit and poll a job:

```bash
curl -X POST http://127.0.0.1:8000/v1/jobs \
  -H "Authorization: Bearer $FP_API_KEY" \
  -H "Idempotency-Key: demo-job-001" \
  -H "Content-Type: application/json" \
  -d '{"task": "Echo hello world", "tools": ["echo"]}'
```

```bash
curl http://127.0.0.1:8000/v1/jobs/<job_id> \
  -H "Authorization: Bearer $FP_API_KEY"
```

<p align="center"><img src="assets/divider.svg" alt="Section divider" /></p>

## Repo map

| Path | Purpose |
|---|---|
| `harness/` | FastAPI gateway, auth, web routes, SSRF guard, KMS envelope crypto, stores, and bounded agent loop |
| `mcp/` | Four FastMCP servers (`github`, `rag`, `gmail`, `rae`) with Dockerfiles |
| `mcp_common/` | Shared HMAC signing, trusted context, and branch-naming helpers |
| `web/` | Static HTML pages, CSS, and vanilla JS (CSP-safe, no inline scripts) |
| `infra/` | Terraform `bootstrap/` and `main/` stacks for AWS deployment |
| `scripts/` | Local demo launcher (`demo_up.ps1`, `demo_client.py`), deploy script, and smoke scripts |
| `tests/` | Unit, integration, Moto DynamoDB, web, and prompt-injection tests |
| `docs/` | Local runbook, threat model, Gmail OAuth notes, and test evidence |
| `assets/` | Logo, wordmark, dividers, and architecture/lifecycle diagrams |

<p align="center"><img src="assets/divider.svg" alt="Section divider" /></p>

## Docs

- [Local development guide](docs/RUN_LOCAL.md)
- [Threat model](docs/threat-model.md)
- [Gmail OAuth setup & limits](docs/gmail-oauth.md)
- [MCP servers overview](mcp/README.md)
- [Terraform infrastructure guide](infra/README.md) and [main stack](infra/main/README.md)
- [Web copy audit](docs/web-copy-audit.md)
- [Test evidence logs](docs/evidence/)

<p align="center"><img src="assets/divider.svg" alt="Section divider" /></p>

## Known limitations

- **In-process queue backend**: `DynamoDBQueue` in `harness/app/store/dynamo.py` currently wraps an in-process `asyncio.Queue`; SQS queues are provisioned in `infra/main/queues.tf`, and wiring `boto3` SQS into the `Queue` interface is planned.
- **Gmail OAuth testing mode**: Live Gmail access requires Google Cloud OAuth credentials and explicit test users while the OAuth consent screen is in testing mode (`docs/gmail-oauth.md`).
- **Dormant invite scaffold**: `InviteStore` and `scripts/create_invite.py` remain in the codebase as a dormant scaffold; open email + password signup is currently active.

<p align="center"><img src="assets/divider.svg" alt="Section divider" /></p>

## Course context

Cloud Infrastructure and Services 25CS2206E, Problem Statement 19, API Management and Microservices.
