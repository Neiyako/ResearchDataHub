# ResearchDataHub (RDH)

**English** · [简体中文](README.zh-CN.md)

[![CI](https://github.com/Neiyako/ResearchDataHub/actions/workflows/ci.yml/badge.svg)](https://github.com/Neiyako/ResearchDataHub/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-0f6b5c.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-0f6b5c.svg)](pyproject.toml)

**Website:** [neiyako.github.io/ResearchDataHub](https://neiyako.github.io/ResearchDataHub/) ·
**Docs:** [documentation hub](https://neiyako.github.io/ResearchDataHub/docs/) ·
**ERA5 guide:** [download ERA5 with Python](https://neiyako.github.io/ResearchDataHub/docs/era5-download/) ·
**GEE guide:** [export Google Earth Engine data](https://neiyako.github.io/ResearchDataHub/docs/gee-export/) ·
**FAQ:** [frequently asked questions](https://neiyako.github.io/ResearchDataHub/docs/faq/)

**AI plans. RDH executes. Human controls.**

RDH is an open-source data acquisition tool for climate and Earth science. Describe what you need, and it finds the right source, splits the work into resumable tasks, downloads, verifies, and hands back an auditable manifest.

It currently covers **Copernicus CDS (ERA5)**, **NSF NCAR GDEX/RDA**, **NASA Earthdata**, **Copernicus Data Space**, and **Google Earth Engine**. If you regularly pull ERA5 or NCAR data in bulk — or want an AI assistant to run the workflow while you keep the final say — this is built for that.

You can use it as:

- a **local web app** for reviewing plans, watching progress, and managing the download queue;
- an **MCP server** for Claude Code, Codex, and other AI coding assistants;
- a **CLI** for running the whole pipeline in a terminal without any AI.

RDH handles the acquisition leg only. It doesn't analyze, plot, or model your data, and it never treats "the file exists" as "the data is correct."

## Quick start

Requires Python 3.12+ and Node.js 20+ (for the frontend build).

```bash
git clone https://github.com/Neiyako/ResearchDataHub.git
cd ResearchDataHub

python -m venv .venv
source .venv/bin/activate          # Windows PowerShell: .venv\Scripts\Activate.ps1

python -m pip install -e ".[api,mcp,sci,cds]"
cd frontend && npm install && npx vite build && cd ..

rdh app init
rdh app open
```

`rdh app open` starts the local `rdh-api` server and opens http://127.0.0.1:8765/downloads.

`rdh app init` creates the database and storage directories, then generates a Local API Key at `<storage.root>/local_api_key` (mode 0600). Same-origin browser requests don't need it; external programs calling the REST API must send `X-RDH-Key: <key>`. This key is separate from any AI provider API key.

Optional extras, installed as needed:

| Extra | What it enables |
|---|---|
| `api` | Local web app (FastAPI + WebSocket) |
| `mcp` | AI assistant integration |
| `sci` | NetCDF and scientific file inspection |
| `cds` | Copernicus CDS / ERA5 |
| `gee` | Google Earth Engine Export |

If you only need the CLI and MCP, skip the browser stack:

```bash
python -m pip install -e ".[mcp,sci,cds]"
```

## Three ways to use it

### 1. In the browser

After `rdh app open`, the download center shows live progress, speed, ETA, and worker status over WebSocket, with replay after a reconnect. Tasks can be paused, resumed, cancelled, retried, and prioritized; closing the browser or restarting the app doesn't interrupt them. While downloads are running, the backend holds a system power assertion (macOS `caffeinate`, Windows `SetThreadExecutionState`, Linux `systemd-inhibit` / `gnome-session-inhibit`), and the page requests a Screen Wake Lock. Both layers are shown in the UI. Set `RDH_KEEP_AWAKE=0` to turn this off entirely.

Under **AI Services**, pick a provider — OpenAI, Anthropic, DeepSeek, Zhipu GLM, Moonshot Kimi, Alibaba Cloud Bailian, SiliconFlow, or a custom endpoint — paste a key, and run a test. The model list comes from the provider in real time. Keys go only to the system keychain or a 0600 local file; the frontend and logs never see them in plaintext.

The AI turns a request into a plan. It calls local tools to verify sources, storage, and task state, streams its tool calls and todo list into the chat, and then produces a conclusion or a structured plan. It only drafts — it does not execute downloads. You review variables, time range, spatial extent, route, request splitting, and directory layout. Confirming runs a second, stricter validation and produces an immutable version; then the AI steps out and the backend takes over.

AI is optional. Plans can be imported manually, and validation and downloads work entirely offline.

### 2. Through an AI assistant (MCP)

Register `.venv/bin/rdh-mcp` as an MCP server (the exact config depends on your assistant), then ask in plain language:

> Fetch ERA5 hourly temperature and wind over China from 2015 to 2024 into `data/raw`. Check the sources and my configuration first; don't download yet.

In MCP, `submit_acquisition` is the only write operation that requires human approval. After dispatching, the agent makes sure `rdh-api` is running, opens the download center, and ends its turn; downloads continue in the background. The CLI equivalents are:

```bash
rdh task submit <plan_id> --open-ui
rdh task submit <plan_id> --no-open-ui --json   # headless: dispatch without opening a browser
```

The command returns only after the API health check passes and the background job is accepted, reporting `job_id` / `worker_id` / `app_url`. Closing the terminal does not stop the download. `RDH_OPEN_UI=0` also disables the automatic browser launch.

### 3. In the terminal

```bash
cp configs/sources.example.yaml configs/sources.yaml

rdh config validate
rdh request validate examples/era5-request.yaml
rdh route plan examples/era5-request.yaml
rdh route evaluate examples/era5-request.yaml --no-probe
rdh route select examples/era5-request.yaml
rdh plan create examples/era5-request.yaml
rdh task run <plan_id> --max-tasks 1 --max-workers 1
rdh report generate <request_id>
```

Start with a small region and a short time range to prove the configuration, then scale up.

## What happens during a run

Say the request is:

> ERA5 hourly temperature and wind over China from 2015 to 2024, saved to `data/raw` in the current project.

RDH works through six stages:

1. **Pin down the request.** Dataset, variables, time range, spatial extent, resolution, format, and destination. Date boundaries, coordinate order, variable names, and units are checked. Platform-specific names are handled by adapters, so you don't have to memorize each archive's vocabulary.
2. **Find a source.** Official endpoints first, then other verified routes. CDS is available as a fallback, but it isn't preferred out of habit. Candidates are compared on dataset and version, variable/time/area coverage, format and resolution, current connectivity, historical success, and measured throughput. Speed never outweighs inconsistent data or unclear provenance, and every choice records its reason.
3. **Check the local environment.** Network, proxy, disk space, dependencies, and credential references. If an account is missing, RDH says what is missing and how to re-check — it will not pretend a connection or download succeeded.
4. **Split the plan.** One request often means many files. Work is split by date, variable, or the largest natural range a source allows, and every task tracks its own state. Independent tasks can run in parallel, bounded by local resources and platform limits so the machine isn't overwhelmed and rate limits aren't tripped.
5. **Download and recover.** Downloads go to temporary files, so a half-written file is never mistaken for a result. Byte ranges are recorded for sources that support ranged requests. Remote files are checked for changes mid-download. Timeouts, transient network errors, and rate limits get bounded retries. After a crash, power loss, or short outage, safely recoverable tasks resume; the rest are marked failed or quarantined.
6. **Verify and deliver.** RDH checks existence, non-emptiness, size, checksums, and whether the format is readable. For supported scientific formats it also checks variables, dimensions, and time coverage. Only files that pass enter the final data directory. Failures go to quarantine with their reasons preserved.

Routing defaults to `bulk-first` (bulk transfer first; CDS is not the default entry point). Alternatives are `official-first`, `best-qualified`, `user-pinned`, and `cds-restricted`. Unimplemented or unverified routes are labeled as such — never disguised as "the data doesn't exist."

## Supported sources

| Source | What it can do | What you need |
|---|---|---|
| Copernicus CDS | Query, plan, and download ERA5 and other CDS datasets | Usually a CDS personal access token |
| NSF NCAR GDEX / RDA | Catalog queries, file discovery, downloads | Public data works directly, subject to platform rules |
| NASA Earthdata | CMR catalog queries and capability declarations | An Earthdata account for protected data |
| Copernicus Data Space | STAC / OData catalog queries and OAuth2 setup | A CDSE account for real downloads |
| Google Earth Engine | Translate dataset requests into Export jobs; return Drive or Cloud Storage artifacts | A Google Cloud project plus a Service Account or authorized-user JSON |

FTP, SFTP, Globus, Zarr, and platforms not listed here are not supported sources. RDH reports them as unimplemented or unverified rather than dressing up a placeholder as a working feature.

## What a run leaves behind

A successful acquisition typically produces:

- verified data files in the directory you chose, such as `data/raw`;
- a `Delivery Manifest` with dataset, files, sizes, checksums, source, and acquisition time;
- download task and retry records;
- an integrity report;
- failed items, missing items, and anything that needs a human decision.

RDH does not overwrite existing final files by default. If a target already contains a file with the same name, it reports the conflict and lets you decide.

Storage layout is controlled by `storage.root` in `configs/defaults.yaml`:

```
raw/          verified raw data
staging/      in-progress downloads
quarantine/   failed or incomplete files
reports/      reports and delivery manifests
manifest.db   task and file registry
```

Keep `raw`, `staging`, and the database on a local disk or external SSD with enough free space; cross-disk delivery may need extra temporary space.

## Security and provenance

- Credentials come from environment variables or controlled config references, never plain logs.
- Tokens and signatures inside presigned URLs are redacted from logs.
- In-progress downloads live in a temporary area and are committed atomically only after verification.
- Raw data is kept read-only by default.
- Corrupted or incomplete files go to quarantine; nothing is silently deleted.
- SQLite records task state, events, and file registrations — the record of what actually happened.

## Workspace memory

Agents are expected to use workspace memory around every task. Before starting, `recall_workspace_memory` retrieves failures and the best-known path for similar work. After finishing, `remember_workspace_memory` records one lesson — for a failure, the symptom, cause, and workaround; for a success, the shortest path and the evidence that verified it.

Memory lives in `<storage.root>/agent/workspace-memory.jsonl`, isolated per workspace, append-only, and free of credentials. `rdh task run`, background jobs, and MCP executions also write a run summary automatically, so the evidence survives even if the agent forgets to debrief. Memory is a historical claim: re-check it against current tool results before relying on it.

## Command reference

```bash
rdh version                         # version, data contract, runtime
rdh init                            # initialize database and storage
rdh doctor                          # read-only health check: env, config, deps, credentials
rdh app init                        # initialize the local app + Local API Key
rdh app open                        # start the server and open the download center
rdh agent bootstrap                 # compact onboarding bundle for agents
rdh config validate                 # validate defaults.yaml / sources.yaml
rdh source list                     # list data sources
rdh db status                       # database status
rdh request validate <request.yaml> # validate a request file
rdh route plan <request.yaml>       # discover candidate routes
rdh plan create <request.yaml>      # create a download plan
rdh plan show <plan_id>             # inspect a plan
rdh task submit <plan_id>           # enqueue for background rdh-api (dispatch and return)
rdh task run <plan_id>              # run in the foreground (debug / headless)
rdh task pause|resume|cancel|retry  # state-machine-checked task control
rdh task recover                    # reclaim leases from lost workers
rdh task reconcile                  # reclaim expired tasks and reconcile files
rdh file verify <path>              # verify a file
rdh report generate <request_id>    # generate a report
```

When a capability isn't implemented, the command fails instead of pretending to succeed.

## Troubleshooting

| Symptom | What it usually means | What to do |
|---|---|---|
| `environment variable ... is not set` | The platform account this request needs isn't configured | Set the variable as described by the provider, then run `rdh config validate` |
| Task stuck in `RETRY_WAIT` | Timeout, transient network error, or rate limiting | Wait for the backoff window, then run the task again |
| Task `FAILED` | Permissions, missing remote file, or a request beyond the source's capability | Read the task detail and report, fix the request or config, then regenerate the plan |
| Task `QUARANTINED` | The file downloaded but failed integrity checks | Check the reason file in quarantine and the report; it is not treated as final data |
| Process exited midway | Crash, power loss, or network outage | Run the same plan again. Completed tasks won't re-download; incomplete ones resume or restart based on remote file identity |

## Platform support and limits

- CI runs lint, strict mypy, offline tests, coverage thresholds, MCP contract checks, and the frontend build on Linux, macOS, and Windows with Python 3.12 and 3.13.
- CI does not cover credentialed downloads from CDS / Earthdata / CDSE or real GEE exports. Verify those once with your own accounts.
- Release packages include the built frontend; source installs need `cd frontend && npm install && npx vite build`.
- AI is optional: plans can be imported manually, and validation and downloads are fully local.

## What RDH doesn't do

- Data cleaning or feature engineering.
- Statistical analysis, modeling, or machine learning.
- Plotting or paper writing.
- Applying for platform accounts on your behalf or bypassing access restrictions.
- Marking unverified files as final results.

Take the delivered data into xarray, MATLAB, R, Python, or whatever comes next.

## Further reading

Most in-depth documentation and the CLI help are currently written in Chinese; this README is the English entry point.

- Installation: [Windows](docs/installation/windows.md) · [macOS](docs/installation/macos.md) · [Linux](docs/installation/linux.md)
- [Agent deployment](docs/AGENT_DEPLOYMENT.md) · [Agent enablement](docs/agent-enablement.md)
- [Local API](docs/api/rdh2-api.md) · [Realtime progress architecture](docs/architecture/REALTIME_PROGRESS_ARCHITECTURE.md)
- [Operations](docs/operations.md) · [Configuration](docs/configuration.md) · [Recovery](docs/recovery.md)
- [Data integrity](docs/data-integrity.md) · [Provider notes](docs/providers/)
- [MCP integration](docs/mcp.md) · [Platform support](docs/platform-support.md)
- Local app: [audit](docs/rdh2/audit.md) · [architecture](docs/rdh2/architecture.md) · [user guide](docs/rdh2/user-guide.md) · [acceptance](docs/rdh2/acceptance.md)
- [Changelog](CHANGELOG.md)

## License

MIT. See [LICENSE](LICENSE).
