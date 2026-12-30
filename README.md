# Futograma

[Open the website](https://strange-noah.github.io/Futograma/) · [Architecture](docs/ARCHITECTURE.md) · [Operating rules](AGENTS.md)

Futograma connects football squads to match participation. Pick a team and a player to inspect matches, dates, opponents, minutes and source issues. The roster reflects who can manage a player's workload during a period. Historical or uncertain membership is shown separately. An unknown minute value is different from a confirmed unused substitute. International coverage can be partial. Check the data date before using the site.

## How it works

From 2027-01-01, GitHub Actions handles only unattended daily acquisition and the associated Pages delivery on separate schedules. Development checks, historical builds and reviewed database promotions run locally. This public repository holds the application. A private data repository holds SQLite, version pointers and evidence. The website consumes a verified static export. It has no database credentials.

- `squad_pipeline/` handles sources, identity, rosters and match facts. Its `cloud/` package handles incremental updates, snapshots, gates and exports.
- `ops/cloud/` contains daily entry points, a workflow template and local release tools. Deployed workflows and pinned source revisions determine what actually runs.
- `web/` contains HTML, CSS and JavaScript. Pages stages these files with version-checked JSON.
- Historical work stays on its own separate revision. See the [module map](docs/ARCHITECTURE.md) before assuming a feature is on main.

## Development

Use Python 3.14 (the supported Actions version) and Node for syntax checks. From a clean checkout run

```sh
python3.14 -B -m ops.repository.local_ci
```

[Local checks](ops/repository/local_ci.py) use synthetic fixtures and report skipped cases. The resulting proposed receipt identifies the tested revision. Real data requires independent acceptance. Never commit a database or source capture. [Pages](.github/workflows/pages.yml) is the deployment entry point. Production releases require separately reviewed data and code.

## Documentation

- [Architecture, data model and execution paths](docs/ARCHITECTURE.md)
- [Deployment](docs/DEPLOYMENT.md) and [recovery](docs/RECOVERY.md)
- [Roster and retry rules](docs/MANAGED_ROSTER_AND_RETRY.md) and [canonical reconciliation](docs/CANONICAL_RECONCILIATION.md)
- Dated reports describe past decisions. They do not select the running version.
