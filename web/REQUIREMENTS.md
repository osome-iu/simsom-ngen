# Web Interface: First-Pass Requirements and Architecture

**Status:** Initial requirements draft  
**Last updated:** October 27, 2026

**Scope:** The existing local SimSoM dashboard and its likely evolution into a
larger public-facing system

## 1. Purpose

SimSoM needs a graphical interface that lets a user configure and run a
simulation, monitor its progress, inspect its results, and export data for
further analysis. The final public interface is not yet defined, so this
document records a first-pass set of requirements based on:

- The task's stated closure criteria.
- Inputs and outputs supported by the simulator today.
- Capabilities already demonstrated by the prototype in this directory.
- Requirements that will become important when the local, single-user
  prototype becomes a shared public system.

These requirements are deliberately provisional. They should be validated
with researchers, analysts, and intended public users before being treated as
a final product specification.

## 2. First-Pass Scope

The first interface should allow a user to:

1. Start one simulation from safe defaults or validated configuration changes.
2. See whether the simulation is ready, running, stopping, complete, or failed.
3. Monitor a small set of scientifically meaningful metrics during and after
   the run.
4. Explore the resulting user-interaction network.
5. Receive actionable validation and runtime errors while keeping diagnostic
   logs separate from the analytical dashboard.
6. Download readable and machine-readable results.

The current prototype is local and single-user. Authentication, multiple
simultaneous jobs, durable run history, resource scheduling, and public data
governance are target-system requirements rather than claims about the current
implementation.

## 3. Inputs

### 3.1 Minimum required input

At the interface level, the user should not be required to understand or edit
the simulator's JSONC file. A valid run requires:

- An MPI process count. The current accepted range is 4–64 and the UI default
  is 8.
- A complete simulator configuration. The interface supplies the canonical
  default configuration and sends only validated overrides when the user
  changes advanced settings.

Consequently, a user can start a default run without changing any fields. The
system—not the user—is responsible for supplying all required default values.

### 3.2 Current run-configuration inputs

The prototype exposes the following inputs. These form the initial candidate
set; they are not necessarily the final public terminology or grouping.

| Group | Inputs | Current validation or interpretation |
| --- | --- | --- |
| Execution | MPI process count | Integer from 4 through 64 |
| Population | Normal-user count; counts for additional default or custom user types | Nonnegative integers; total population must be greater than zero |
| User types | Fill an add-user-type card using a Bad actor preset or custom values; add and remove types in advanced configuration | Types appear in the active list after being added; custom types start with the Normal model settings; any type can be removed and Normal can be restored |
| Participation | Lurker ratio for each configured user type | Values from 0 through less than 1 |
| User quality | Quality mix for each user type | From 0–1; lambda slope retains its configured default |
| Activity | Power-law activity exponent for each user type | Greater than -3 and less than -1; spinner step 0.1, from -2.9 to -1.1 |
| Within-type following | Average number of friends for each user type | Integer from 10 through 200; defaults to 20 and must be less than the number of users in a populated type |
| Cross-type following | Cross-type link density for each user type | From 0–1; zero creates no cross-type links |
| Feed construction | Feed size; inventory-size multiplier; out-of-network ratio | Positive multiplier; ratio from 0–1 |
| Candidate lookback | Engagement lookback as a population multiplier | Positive number |
| Action behavior | Mean and standard deviation for like, post, repost, reply, and quote | Two nonnegative numbers per action type |
| Worker execution | Worker batch size; action insert chunk size; idle sleep | Positive batch/chunk sizes; nonnegative sleep |
| Policy | Enabled state; quality threshold; polling interval | Threshold from 0–1; nonnegative interval |
| Analytics | Evaluation interval and its simulated-hours or average-actions-per-user unit | Nonnegative interval |
| Termination | Stop at an average-actions-per-user limit; stop on average-quality convergence; convergence threshold and EMA rho | At least one stopping or convergence criterion must remain enabled |
| Completion | Dump database on termination | Boolean |

The Normal-user count, the two stopping-criterion toggles, the
average-actions-per-user limit, and the MPI process count remain visible in the
main launch area. Counts and model settings for additional user types are
shown in the active list after the user adds them in the collapsible
**Advanced configuration** section.

### 3.3 Analysis and visualization controls

These controls do not change the simulation. They change how results are
explored:

- Filter/highlight nodes by user type, with additive selection and types listed
  in configuration order.
- Filter/highlight edges by interaction type, with additive selection.
- Adjust the force-layout link distance.
- Adjust node-size and edge-thickness rendering scales.
- Rotate, pan, and zoom the 3D network, including dedicated zoom buttons.
- Select a visible node or edge to inspect its attributes in a modal.
- Select an export format.

### 3.4 Likely future inputs

The public system will probably require the following additions. These remain
open requirements until confirmed with stakeholders:

| Candidate input | Why it is needed | Priority |
| --- | --- | --- |
| Run/scenario name and description | Makes saved runs understandable and shareable | High |
| Random seed | Required for reproducibility and controlled comparisons | High |
| Saved configuration template | Supports repeatable experimental designs | High |
| Simulator/code version | Prevents comparisons across incompatible implementations | High |
| Resource or cost limit | Protects a shared system from unbounded jobs | High |
| Output sampling/detail level | Controls database, network, and download size | Medium |
| Baseline run for comparison | Enables comparative analysis rather than isolated inspection | Medium |
| Imported network or initial dataset | Supports studies beyond synthetic defaults | Medium, subject to governance |
| Visibility and sharing setting | Controls private, team, or public access to a run | High for public deployment |

## 4. Outputs and Visualizations

### 4.1 Run state and feedback

The interface must display:

- Run state: ready, running, stopping, completed, or failed. A future shared
  system may add a queued state.
- Validation errors in terms the user can act on.
- Whether analytics or network data is unavailable, still loading, or
  truncated.
- Empty result containers before the first analytics snapshot without
  presenting the absence of analytics as an error.

### 4.2 Summary outputs

The current prototype demonstrates these first-pass summary outputs:

| Output | Current presentation | Purpose |
| --- | --- | --- |
| User and interaction counts | Network summary | Confirms the network size and distinguishes total from displayed counts when filtered |
| Original-post count | Network summary | Reports posts that have no parent-author endpoint to draw as an edge |
| Average actions per user | Network summary | Normalizes activity by population |
| Simulated time | Digital and analog clock | Shows model time separately from wall-clock runtime |
| Average content quality | Timeline over simulated time | Tracks the primary quality outcome |
| Run outcome and reason | Status beneath the timeline | Distinguishes evolving, converged, stopped, and failed runs and explains why the run ended |
| Policy coverage and intervention ratio | Additional run analytics | Summarizes policy processing and action |
| Software and simulated runtime | Additional run analytics | Separates compute time from modeled time |
| Average users followed | Additional run analytics | Summarizes outgoing follower-network links without duplicating the equivalent network-wide follower average |
| Interaction types | Additional run analytics | Shows each action type as a percentage of simulated activity |

### 4.3 Time-series and distribution visualizations

The first pass plots average content quality across analytics snapshots with
simulated time on the horizontal axis. Hovering a point exposes its simulated
time and quality value. Convergence status and its reason accompany the chart.

Future evaluation should determine whether users need uncertainty intervals,
replicate comparisons, normalized rates, statistical tests, or annotations for
policy/configuration changes.

### 4.4 Network visualization

The current 3D network view establishes these requirements:

- Users are nodes and user-to-parent-author interactions are directed edges.
- Node and edge colors identify user and interaction
  types without serving as the only labels.
- Node size may encode activity while retaining an adjustable global scale.
- Users can hide interaction types without changing the underlying data;
  hidden edges cannot be selected and nodes connected only by hidden edges are
  de-emphasized.
- Hover and selection operate only on the currently visible network, and node
  highlighting honors the active interaction filters.
- Selecting a node exposes user type, activity, quality, incoming/outgoing
  interactions, and visible neighbors.
- Selecting an edge exposes the actor, parent author, readable simulated
  time, content quality, appeal, views, and moderation status.
- When only a limited subset of nodes or edges is
  loaded, the interface will show both total and displayed counts.

The local dashboard returns at most 50,000 nodes and 100,000 edges. If the full
network exceeds either limit, the API selects the lowest k-core that satisfies
both limits.

### 4.5 Diagnostics

- The local API retains bounded process output for troubleshooting.
- Logs must not be parsed as the authoritative analytics source; structured
  database results are authoritative.
- A public deployment should correlate logs with a durable run ID and restrict
  access to users authorized to view that run.

### 4.6 Downloads and reports

The first pass supports:

- A standalone, print-friendly HTML report.
- Analytics snapshots as flattened CSV.
- Network nodes as CSV.
- Network edges as CSV.
- A complete JSON package containing run state, analytics, network data, and
  configuration.

A public system should generate durable, versioned report artifacts on the
server for large runs and reproducibility. Client-side generation remains
useful for immediate downloads of the currently loaded view.

## 5. How the Interface Interacts With the Simulator

### 5.1 Current interaction sequence

1. The React application requests editable defaults from Flask.
2. The user starts a run with an MPI process count and optional configuration
   overrides.
3. Flask validates the request, merges overrides with canonical defaults, and
   writes a temporary run-specific configuration when needed.
4. The run manager launches `libs/simsom/run_simulation.py` as a subprocess
   using the same Python environment as the API.
5. The simulator starts its MPI processes and writes durable simulation and
   analytics state to PostgreSQL. It also writes diagnostic logs.
6. The browser polls every five seconds for run state, structured analytics,
   and the current simulated clock value.
7. Flask obtains analytics and network JSON from PostgreSQL. The frontend does
   not infer results from console or log text.
8. As analytics snapshots arrive, the browser refreshes the network dataset
   for Helios rendering, including while the simulation is running.
9. A stop request asks the run manager to terminate the active subprocess.
10. Visualization reports and files are generated from data currently loaded
    by the frontend; complete follower-network and database artifacts are
    generated and streamed by the API.

### 5.2 Current HTTP contract

| Method and route | Purpose |
| --- | --- |
| `GET /api/health` | Check API availability |
| `GET /api/config/defaults` | Get the validated, editable default values |
| `POST /api/runs` | Start a run with `numProcs` and optional config overrides |
| `GET /api/runs/current` | Get current run state and bounded process output |
| `POST /api/runs/current/stop` | Stop the active local run |
| `GET /api/results` | Get the analytics series and lifecycle state |
| `GET /api/network?edgeLimit=...&nodeLimit=...` | Get network nodes, edges, and k-core filtering metadata |
| `GET /api/exports/follower-network.csv` | Download the complete initial directed follower network |
| `GET /api/exports/database.sql.gz` | Download gzip-compressed SQL with the simulator schema, data, and saved clock state after the run finishes |

### 5.3 Required simulator-facing contract

The interface should continue to depend on a structured contract rather than
simulator internals. At minimum, that contract should provide:

- A stable run identifier and explicit lifecycle states.
- A versioned, machine-readable input schema with defaults and validation
  rules.
- An asynchronous start operation; a web request must not remain open for the
  duration of a simulation.
- Graceful cancellation and a terminal result describing why a run stopped.
- Structured progress/analytics records associated with the run ID.
- Versioned output schemas and explicit units for every measurement.
- The exact effective configuration, random seed, simulator version, and code
  version used by the run.
- Separate channels for structured results, logs, and downloadable artifacts.
- Isolation so one user's run cannot overwrite or expose another user's data.

## 6. Architecture

### 6.1 Current local prototype

```mermaid
flowchart LR
    Browser[React + Vite dashboard]
    API[Flask API]
    Manager[In-memory RunManager]
    Runner[run_simulation.py]
    MPI[MPI simulator processes]
    DB[(PostgreSQL / simsom schema)]
    Logs[(simsom.log)]
    Helios[Helios 3D renderer]
    Exports[Client-side reports and files]

    Browser -->|HTTP polling and commands| API
    API --> Manager
    Manager -->|subprocess| Runner
    Runner --> MPI
    MPI --> DB
    MPI --> Logs
    API -->|structured analytics via psql| DB
    API -->|bounded tail| Logs
    Browser --> Helios
    Browser --> Exports
```

This architecture is appropriate for evaluating the interaction model on one
developer machine. Its important limitations are:

- Only one active run is supported.
- Run state exists primarily in API process memory.
- There is no authentication, authorization, queue, or resource quota.
- The database schema is shared rather than isolated by durable run identity.
- Browser polling is used instead of event streaming.
- The API shells out to `psql` rather than using a pooled database driver.
- Process termination is local and is not a distributed job-cancellation
  protocol.

### 6.2 Proposed public-facing architecture

```mermaid
flowchart LR
    User[Browser]
    Frontend[Hosted React frontend]
    Gateway[API gateway / Flask application]
    Identity[Authentication and authorization]
    Runs[Run service]
    Queue[(Job queue)]
    Workers[Container or HPC job workers]
    Simulator[Versioned SimSoM execution]
    Results[(Run-scoped PostgreSQL results)]
    Objects[(Object storage: logs, dumps, reports)]
    Stream[Progress event stream]
    Reports[Report/export worker]

    User --> Frontend
    Frontend --> Gateway
    Gateway --> Identity
    Gateway --> Runs
    Runs --> Queue
    Queue --> Workers
    Workers --> Simulator
    Simulator --> Results
    Simulator --> Objects
    Simulator --> Stream
    Stream --> Gateway
    Gateway -->|SSE or WebSocket| Frontend
    Gateway --> Results
    Reports --> Results
    Reports --> Objects
    Frontend -->|authorized artifact download| Objects
```

Recommended boundaries:

- **Frontend:** configuration forms, result exploration, accessibility, and
  lightweight exports.
- **Web/API application:** authentication, validation, run ownership, API
  contracts, and result queries.
- **Run service:** durable run lifecycle, queue submission, cancellation,
  retries, and resource limits.
- **Execution workers:** isolated, versioned simulator jobs on containers, a
  scheduler, or an HPC environment.
- **Results store:** run-scoped structured analytics and queryable network data.
- **Object store:** logs, database dumps, large network exports, and generated
  reports.
- **Progress channel:** server-sent events or WebSockets for efficient status
  updates, with polling retained as a fallback.

A modular Flask application can implement these logical boundaries initially;
they do not require immediate deployment as independent microservices.

### 6.3 Suggested evolution

1. **Prototype hardening:** add durable run IDs, a Python PostgreSQL driver,
   schema-versioned API responses, explicit units, random seed capture, and
   graceful cancellation.
2. **Shared internal service:** add authentication, run history, per-run data
   isolation, a job queue, resource quotas, and server-generated artifacts.
3. **Public release:** add scalable execution, accessibility validation,
   privacy/retention controls, rate limiting, audit trails, monitoring, and a
   reviewed public data policy.

## 7. Nonfunctional Requirements

| Area | First-pass requirement |
| --- | --- |
| Reproducibility | Preserve effective configuration, seed, simulator version, code revision, and output-schema version for every run |
| Security | Validate all inputs server-side; never accept arbitrary commands, paths, DSNs, or executable names from the browser |
| Privacy | Associate runs and artifacts with an owner and an explicit visibility/retention policy before public deployment |
| Reliability | Persist lifecycle state independently of the API process and make terminal states recoverable after restart |
| Performance | Avoid sending unbounded logs or networks to the browser; expose aggregation and pagination for large results |
| Accessibility | Provide keyboard-operable controls, text alternatives, non-color encodings, readable tables, and reduced-motion support |
| Observability | Correlate API requests, worker logs, simulator logs, and metrics with a run ID |
| Compatibility | Support current major browsers; provide a useful non-3D fallback when WebGPU/WebGL2 is unavailable |
| Scientific clarity | Display units, definitions, data provenance, truncation/sampling notices, and the distinction between measured and derived values |

## 8. Open Questions

The following questions should drive the next stakeholder discussion:

1. Who is the primary first user: simulator developer, social-science
   researcher, policy analyst, student, or member of the public?
2. Which parameters should be exposed, renamed, grouped, or hidden for each
   audience?
3. Is the main analysis workflow a single run, repeated runs, parameter sweeps,
   or comparison against a baseline?
4. Which outcome measures are scientifically required, and what definitions
   and units should accompany them?
5. Must progress be visible while a run is active, or is post-run analysis
   sufficient for large jobs?
6. What run sizes and concurrent-user counts should the architecture support?
7. Which network sampling or aggregation methods are acceptable for large
   simulations?
8. What data may be uploaded, shared, or published, and how long should runs
   and artifacts be retained?
9. Should reports be citable, and if so, what run/version identifier and
   provenance metadata are required?
10. What accessibility standard and browser/device support level are required
    for the public release?

## 9. Closure-Criteria Traceability

| Task criterion | Covered by |
| --- | --- |
| We have a list of inputs | Section 3 |
| We have a list of outputs and visualizations | Section 4 |
| We know how the interface should interact with the simulator | Section 5 |
| We have an idea for a system architecture | Section 6 |
| This information is documented | This document |

This draft satisfies the task as a first-pass requirements artifact. The open
questions are expected follow-up work, not omissions that prevent the initial
requirements exercise from closing.
