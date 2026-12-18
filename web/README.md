# SimSoM Web Dashboard

See [INITIAL_REQUIREMENTS.md](INITIAL_REQUIREMENTS.md) for the concise
pre-implementation proposal. [REQUIREMENTS.md](REQUIREMENTS.md) contains the
more detailed requirements, simulator contract, and current-to-public system
architecture. [INPUT_OUTPUT_CATALOG.md](INPUT_OUTPUT_CATALOG.md) is the
exhaustive inventory of inputs accepted and outputs produced by the underlying
Python/MPI simulator itself.

The dashboard has a Flask API that can start one local simulator run at a time
and reads the structured snapshots stored in `simsom.analytics_summary`; it does
not parse the simulator log. Its 3D network panel uses `helios-network` and
`helios-web` to render simulator users as nodes. Replies, likes, reposts, and
quotes become directed edges from the acting user to the author of the parent
post. Original posts (root posts with no parent) have no second user endpoint,
so the panel reports them as a separate count instead of drawing synthetic
edges.

The graph uses a spread-out GPU force layout. Node size maps the full logarithmic range of weighted degree (the sum of incoming and outgoing interaction frequencies) into a bounded visual size range. Repeated interactions with the same actor, parent author, and action type are represented by one weighted edge whose width increases logarithmically with its interaction frequency; likes, reposts, replies, and quotes remain separate color categories. Its on-canvas controls adjust the Helios link-distance, node-size, and edge-width parameters without rebuilding the network. Interaction-type checkboxes hide selected edge categories and de-emphasize nodes that are no longer connected by a visible interaction. Selecting a visible node or edge opens a modal with its user-facing details.

The results dashboard places the network beside a digital and analog simulated
clock and an average content quality timeline plotted over simulated time. The
timeline also reports convergence status and its reason. Less prominent
quality, policy, runtime, network, and timing measurements remain available in
the collapsible **Additional run analytics** section.

## Running with Docker

From the repository root, run:

```bash
docker compose --profile gui up --build dashboard
```

Open `http://127.0.0.1:5173`. Compose starts the database, web API, and compiled
frontend. The MPI simulator starts inside the API container only after **Run
simulator** is selected. No local Python, Node.js, MPI, or PostgreSQL
installation is required.

Stop the foreground services with `Ctrl+C`, then clean up with:

```bash
docker compose --profile gui down
```

To also delete the persisted PostgreSQL data and start completely fresh, run:

```bash
docker compose --profile gui down --volumes
```

Only include `--volumes` when the existing database data should be deleted.

## Running locally

### PostgreSQL preflight

The web API launches the simulator against PostgreSQL, so the database server
must be running and the server must have the `simsom_clock` extension files
installed before a run can start. On an Apple Silicon Mac using Homebrew, the
repository's current PostgreSQL 18 setup is:

```bash
brew services start postgresql@18
export PATH="/opt/homebrew/opt/postgresql@18/bin:$PATH"

pg_isready -d postgres
psql -X -d postgres -c "SELECT 1;"
psql -X -d postgres -tAc \
  "SELECT name, default_version
   FROM pg_available_extensions
   WHERE name = 'simsom_clock';"
```

If the machine uses another supported Homebrew formula, such as
`postgresql@14`, substitute that formula and its matching paths throughout.

The first command should report `accepting connections`, the second should
return `1`, and the extension query should return a `simsom_clock` row. The
connected database role must also be a PostgreSQL superuser because the
simulator drops and recreates the extension at the beginning of a run. If the
server is not accepting connections, inspect and restart the installed formula
with:

```bash
brew services list
# Replace postgresql@18 if a different version is installed.
brew services start postgresql@18
```

If the extension query returns no row, build and install the clock extension
from the repository root:

```bash
make -C libs/simsom/db/clock
make -C libs/simsom/db/clock install
```

When multiple PostgreSQL installations exist, build and install against the
`pg_config` for the same major version as the running server:

```bash
REAL_PG_CONFIG=/opt/homebrew/opt/postgresql@18/bin/pg_config \
  make -C libs/simsom/db/clock clean
REAL_PG_CONFIG=/opt/homebrew/opt/postgresql@18/bin/pg_config \
  make -C libs/simsom/db/clock
REAL_PG_CONFIG=/opt/homebrew/opt/postgresql@18/bin/pg_config \
  make -C libs/simsom/db/clock install
```

If the install step reports `Permission denied`, run it as the user that owns
that PostgreSQL/Homebrew installation or ask an administrator to install the
extension files. Do not run the dashboard or simulator itself with `sudo`.

The API repeats these checks before launching MPI. If PostgreSQL is stopped or
the extension is unavailable, the dashboard reports the setup problem instead
of starting a run that stalls during clock initialization. The simulator
creates the extension object inside the database for each run; the preflight
checks `pg_available_extensions` only to confirm that the server-side extension
files are installed.

For remote databases, use the configured DSN instead of `postgres` and install
the extension files on the database server. The root [README](../README.md#manual-installation)
contains the complete manual PostgreSQL setup instructions.

### Start the dashboard

From the repository root, install the web dashboard's Python dependencies:

```bash
./venv/bin/python -m pip install -r requirements.web.txt
```

From the repository root, start the API with the project environment's Python:

```bash
./venv/bin/python -m web.api_server
```

In a second terminal, install the frontend packages once and start Vite:

```bash
cd web/frontend
npm install
npm run dev
```

Open `http://127.0.0.1:5173`.

## Configuration

The API defaults to database DSN `postgres` and schema `simsom`. Override them
before starting the API with `SIMSOM_DATABASE_DSN` and
`SIMSOM_DATABASE_SCHEMA`. `SIMSOM_PSQL_BIN` can point to a specific `psql`
executable when more than one PostgreSQL installation is present. If the API is
running on another address, set `SIMSOM_API_PROXY` when starting Vite.

The network endpoint returns at most 50,000 nodes and 100,000 interactions to keep the browser renderer responsive. When the full network exceeds either limit, the endpoint uses `python-igraph` to select the lowest k-core level that fits both limits and reports the level used. PostgreSQL streams the endpoint pairs to a temporary file, so the API does not build a multi-million-edge JSON object before filtering. Returned interactions are then represented as weighted edges by source user, target user, and interaction type. Smaller networks are returned without filtering.
Helios requires a modern browser with WebGPU or WebGL2 support.

The main launch card shows the Normal-user population. Choose **Advanced
configuration** to add a Bad actor or custom type and create other
run-specific overrides without editing the JSONC file. Choose a preset to fill
in the add-user-type card, or enter a custom name and settings, then select
**Add user type**. Custom types start with the Normal model settings. Bad actor
and custom types begin with zero users. Any active type, including Normal, can
be removed; the Normal preset appears when Normal is not configured. Each type
has an editable lurker ratio, quality mix, activity exponent, average number of
friends, and cross-type link density. The activity exponent must be greater than
-3 and less than -1. The average number of friends defaults to 20, must be from
10 through 200, and must be less than the number of users in a populated type. Quality lambda
slope retains its configured default. Cross-type density ranges from 0 to 1 and controls links created by that type;
other types can still follow it. The form also exposes feed inventory, action
distributions, worker throughput, policy and analytics polling, termination
criteria, and final dump behavior. The API validates those overrides, merges
them over the canonical default config, writes a temporary config for that run,
and removes it when the simulator exits. Database connection and executable
settings are intentionally not editable from the browser.

Cross-type links use the simulator's `preferential_attachment` function and
the configured density; the Normal type defaults to `0.0003`. The API accepts
`no_edges` for types that should not create cross-type links.

## Exporting results

After the first analytics snapshot, choose **Export results** above the
dashboard. The dashboard can download:

- A standalone, print-friendly HTML report with the average content quality
  timeline, simulated time, convergence result, network statistics, additional
  run details, and the run configuration.
- An analytics CSV containing every snapshot and flattened nested measurements.
- Separate CSV files for the users and aggregated interactions currently loaded into the interaction-network visualization.
- A complete initial follower-network CSV containing directed `user_id` to `friend_id` relationships.
- A gzip-compressed PostgreSQL `.sql.gz` file containing the configured schema and its data, `CREATE EXTENSION simsom_clock`, and the saved clock state after the run finishes. Decompress it to read the SQL or stream it into `psql` to restore. The target server needs the extension files installed; the project Docker database image includes them.
- A complete JSON export containing run state, analytics, network data, and
  configuration.

The HTML report can be opened in a browser, shared as a file, or printed to PDF. Interaction-network exports reflect the rows loaded by the dashboard; the report identifies when k-core filtering limited the node or edge set. The follower-network CSV and database SQL file are generated by the API from PostgreSQL and streamed as file downloads.

To read a downloaded SQL export without changing the file, run `gzip -dc /path/to/simsom-YYYYMMDD_HHMMSS-database.sql.gz | less`. To restore it using the project Docker database, first start the database and create a new database for this export. Run these commands from the repository root, using a fresh database name for each restore:

```bash
docker compose up -d database
docker compose exec database createdb -U simsom simsom_sql_restored
```

Then restore the downloaded file with this command:

```bash
gzip -dc /path/to/simsom-YYYYMMDD_HHMMSS-database.sql.gz | \
  docker compose exec -T database psql -X -U simsom -d simsom_sql_restored
```

The restored data is now in the separate `simsom_sql_restored` database. Connect to that database to inspect it:

```bash
docker compose exec database psql -U simsom -d simsom_sql_restored
```

At the `psql` prompt, list the restored tables and look at a few rows:

```sql
\dt simsom.*
SELECT * FROM simsom."user" LIMIT 10;
SELECT * FROM simsom.action ORDER BY action_id DESC LIMIT 10;
```
