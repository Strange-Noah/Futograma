# Futograma

[Open the website](https://strange-noah.github.io/Futograma/) · [Architecture](docs/ARCHITECTURE.md) · [Operating rules](AGENTS.md)

Futograma connects football squads to match participation. Pick a team and a player to inspect matches, dates, opponents, minutes and source issues. The roster reflects who can manage a player's workload during a period. Historical or uncertain membership is shown separately. An unknown minute value is different from a confirmed unused substitute. International coverage can be partial. Check the data date before using the site.

## How it works

GitHub Actions runs acquisition and publication separately. This public repository holds the application. A private data repository holds SQLite, version pointers and evidence. The website consumes a verified static export. It has no database credentials.

- `squad_pipeline/` handles sources, identity, rosters and match facts. Its `cloud/` package handles incremental updates, snapshots, gates and exports.
- `ops/cloud/` contains hosted entry points and workflow templates. Deployed workflows and pinned source revisions determine what actually runs.
- `web/` contains HTML, CSS and JavaScript. Pages stages these files with version-checked JSON.
- Historical work stays on its own separate revision. See the [module map](docs/ARCHITECTURE.md) before assuming a feature is on main.

## Development

Use Python 3.14 (the supported Actions version) and Node for syntax checks. From a clean checkout run

```sh
python -m pip install -r requirements-cloud.txt
python -m unittest discover -s tests/cloud -v
python ops/repository/check_tracked.py
node --input-type=module --check < web/app.js
```

[CI](.github/workflows/ci.yml) uses synthetic fixtures. Hosted-only tests may skip locally. CI does not certify real data. Never commit a database or source capture. [Pages](.github/workflows/pages.yml) is the deployment entry point. Production releases require separately reviewed data and code.

## Documentation

- [Architecture, data model and execution paths](docs/ARCHITECTURE.md)
- [Deployment](docs/DEPLOYMENT.md) and [recovery](docs/RECOVERY.md)
- [Roster and retry rules](docs/MANAGED_ROSTER_AND_RETRY.md) and [canonical reconciliation](docs/CANONICAL_RECONCILIATION.md)
- Dated reports describe past decisions. They do not select the running version.
