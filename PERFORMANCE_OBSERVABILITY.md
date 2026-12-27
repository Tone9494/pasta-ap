# Performance Observability

`shared/performance_metrics.py` records technical job and request measurements.
Backend job behavior and phase boundaries are documented in
[Backend observability](backend/BACKEND_OVERVIEW.md#observability). Frontend
request integration is described in [Frontend Core](frontend/features/core/CORE.md).

## Configuration

- `PERFORMANCE_METRICS_ENABLED`: enables measurements; default `true`.
- `PERFORMANCE_REQUEST_SAMPLE_RATE`: sampling fraction for ordinary requests; default `0.10`.
- `PERFORMANCE_SLOW_REQUEST_MS`: threshold for recording slow requests; default `750`.

Configuration follows the shared project-root file/environment rules. Disabling
measurements prevents writer startup and measurement writes. Database setup uses
scripts `01` through `04` in `database/scripts/`.

## Job records

`prepare_upload` measures reading, decoding and normalizing the original
upload in `unpack_archipelago`. `generate` measures tracker validation, row
construction, database writes and status publication. Retries reuse the
decoded payload and accumulate phase times in the same job. `move_upload`
measures the initial archive attempt in the job that committed the outcome.
An archive retry does not start a new generation job.

For `cheesy_sync`, the frontend records `manual` for a button request and
`admin_open` for work requested on opening an admin page. Requests that join
pending work do not queue another job. Timed worker executions use
`automatic`. A worker execution without a matching recorded request can
appear as `backend`. Tracker refresh sampling does not apply to Cheesy jobs.

`performance_jobs` stores requested/start/finish times, queue/execution/total
milliseconds, job type, trigger, status, numeric room ID, attempt/request counts,
worker ID, error class and controlled phase timings. Room IDs have no foreign key,
so measurements can outlive room cleanup. `run_token` makes start/finish events
idempotent. Event-time matching assigns requests to eligible executions; a request
submitted after an execution starts is not attached to that execution.

Coalesced requests contribute to `request_count`. Missing observed requests use
`request_count=0`, `queue_wait_ms=NULL` and `total_ms=NULL`: their wait is unknown.
Measurement-only advisory locks serialize matching for the same room/job type
on separate connections. Before writing a batch, the writer acquires each distinct
job-correlation lock once in sorted key order. Events retain their batch order,
and the locks remain held through the batch transaction's commit or rollback.
Request measurements do not acquire job-correlation locks. These locks do not
own application queues.

Job-specific recording and automatic-refresh selection are defined in the
[backend reference](backend/BACKEND_OVERVIEW.md#observability).

## Request records

`performance_requests` stores named Flask endpoints, HTTP method/status, start
time, duration, sampling/slow flags and a technical worker ID. Room requests can
include numeric room IDs, controlled phase timings, SQL statement count/time,
maximum statement time and numeric workload quantities. Measurement does not
store complete URLs, seeds, Discord identities, sessions, passwords or payloads.

Room views and manage-room General/Rename/Roundup requests measure context,
metadata, rows and rendering at their existing boundaries. SQL timing surrounds
existing statements; it does not run extra diagnostic SQL or record SQL text and
parameters. Live-update status polls use indexed context/options reads; data
fetches use the corresponding rendering/read phases.

Ordinary requests are randomly sampled; slow requests and HTTP 5xx responses are
recorded regardless of sampling. Use only `is_sampled=TRUE` rows for general
latency percentiles. Parent and nested phase timings must not be added together.

## Failure isolation and interpretation

A bounded in-memory queue feeds a daemon writer with its own PostgreSQL connection
and small batches. Lock and statement timeouts are 250 and 1,000 ms. Full queues,
connection failures and lock conflicts can discard measurements with rate-limited
logging. Measurement failures do not fail requests or business jobs. Process
termination can lose buffered events or leave incomplete job measurements.

Missing measurements do not establish missing application work. Null wait times
are not zero waits. Selected slow/error job records cannot establish overall
throughput or error rates. Compare equivalent populations and matching event-time
windows. A diagnostic SQL timing log before commit does not establish a successful
transaction or a particular lock/query plan.
