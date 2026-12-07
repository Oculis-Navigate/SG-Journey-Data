# SG Journey Data

Reproducible preprocessing for Oculis Journey. This repository generates **public network data**, not a routing server, passenger history or official bus timetable. The app keeps the last verified compatible generation and performs route search itself. No R2, database, LTA account key, OneMap account or paid storage is required for this repository.

## Repository responsibilities

| Source | Purpose |
|---|---|
| Existing Oculis LTA broker | BusStops, BusRoutes, BusServices and authenticated Rail GTFS bytes; key stays on the Worker |
| [SG-Rail-Data](https://github.com/Oculis-Navigate/SG-Rail-Data) | Reviewed canonical stations/entrances and exact GTFS alias generation |
| [BBBike Singapore](https://download.bbbike.org/osm/bbbike/Singapore/) | OSM pedestrian network (© OpenStreetMap contributors) |
| [OpenTripPlanner 2.9.0](https://www.opentripplanner.org/) | Local build-time directed walking queries; SHA-256-pinned Maven artifact |
| Oculis native app | Future compatible artifact loader, unified route-round search, actual clock/transfer revalidation and live refinements |

No source archives, OTP graph, Java runtime or generated payloads are committed to Git. The graph is built in temporary storage for preprocessing and discarded. OTP 2.9.0 includes the upstream [turn-restriction graph-size fix](https://github.com/opentripplanner/OpenTripPlanner/pull/6908) for the [2.8.x build stall](https://github.com/opentripplanner/OpenTripPlanner/issues/6896) observed in Actions. The first fixed stable version is pinned with its SHA-256; the 2.10.0 alternative was tested but changes walking coverage more substantially (see REVIEW.md). Operational OTP hosting for dynamic start/end walking is a separate task; existing 2.8.1 graphs and benchmark results are not interchangeable with the new model.

## Build locally

Requirements: Python 3.9+ (standard library only), Java 25, network access to the fixed public sources above and up to 4 GiB Java heap. Use an owned temporary output directory, not the application repository or a current production graph.

```sh
python3 -m unittest discover -s tests -v
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
python3 journey_data.py build --output "$work/candidate"
python3 journey_data.py validate "$work/candidate"
```

A build stops **before producing anything** if source acquisition, release manifest/digests, the reviewed physical network compatibility join, walking service, or artifact validation fails. Train schedule-only updates are accepted automatically. It never replaces an existing output directory. An explicitly supplied `--rail-archive /path/to/exact/reviewed.zip` or `--sample-pairs 1200` is a local research input and **cannot be published**. `--osm` and `--otp-jar` permit reproducing saved public inputs (OTP digest remains mandatory); the manifest binds actual bytes. Default outdoor maximum transfer radius is 500 m; 300/800/1000 are available for separate coverage comparisons, not claims of complete network coverage. OTP startup has a ten-minute readiness budget (`--startup-timeout` 60–900 seconds); the generator verifies actual graph boarding IDs via local GraphQL, prints bounded progress every 60 seconds, and includes the last 16 KiB of the OTP build log on startup failure. It never treats a startup log phrase alone as graph availability.

### Artifacts

| File | Content |
|---|---|
| `manifest.json` | Schema, generation ID, exact input hashes, release version, walk profile/radius, dated acquisition, coverage/failure counts, output byte sizes and SHA-256, attribution and explicit limits |
| `nodes.json` | Sorted public identities: LTA bus stop, canonical station/exit, concrete GTFS boarding point; source coordinates and entrance hours |
| `transfer-costs.json` | Directed modeled walking edges `[fromIndex,toIndex,ceilMetres,ceilSeconds,originSnapMetres,destinationSnapMetres]`, indexing `nodes.json` |
| `bus-running-times.json` | Ordered route/sequence/stop occurrences and day-specific adjacent estimated duration, provisional spread and basis; null for unsupported segment |

Build rules:

- Bus pagination uses original authorized source, validates unique stop/route-call keys, profile joins and page acquisition ages. Preserve repeated visits and gaps; do not fill a missing call. `busSourceSHA256` hashes sorted complete raw table rows, canonical JSON UTF-8, not the app's timestamp-based cache ID. Native consumption will need a matching source semantic fingerprint/validation contract; do not compare it to an unrelated native cache digest.
- Rail station and entrance assets are verified against the release manifest and embedded Stage 1 lineage. The actual GTFS ZIP must match the reviewed `rail-network-v1` fingerprint (or exact historical ZIP for older releases without a known fingerprint). The one-time binding for the reviewed November source is migrated explicitly. Timetable-only changes reuse existing identities; actual physical/line changes fail closed. No parent/station-centroid guess. Closed entrances omitted; opening hours kept for use-time recheck. Platform IDs are not proof of a physical indoor location.
- Compute actual directed OTP `WALK` paths for Bus↔Bus/Bus↔entrance pairs within geographic radius and actual walking radius, and each entrance↔platform / platform↔platform pair within a station. Validate path duration, endpoint IDs, geometry and ≤30 m snaps, no zero-duration distinct-identity edge. No reverse-path inference, no fake bus GTFS or constant walk-speed approximation. Store costs only; selected passenger geometry must still be obtained and validated at use. Unavailable path counts do not mean inaccessible in reality, and no step-free or physical-access claim is made.
- Adjacent bus running priors use published first/last differences, reject negative/incomplete intervals, allow one valid clock, interpolate bounded wider intervals, then use same-route/day effective speed where supported. No missing operating-day invented service. These are separate from bus waiting/frequency and live `BusArrival`. Additive adjacent priors may differ from the planner's direct endpoint timing; final clock retiming and independent calibration are needed. No exact bus timetable is exported.
- Generation ID is SHA-256 of canonical source/config/builder input identity, including stable rail network fingerprint rather than full timetable hash. The exact train ZIP used for a graph build is recorded separately as `buildRailScheduleSHA256`, with walk reference date. `--previous-manifest` skips unchanged input builds even when a timetable-only update changes the ZIP. Validate all output bytes, identities, counts and source bindings before activation. Manifest `publicationCandidate` means a full non-sampled current compatible build, **not** legal permission or production readiness.

## GitHub Actions / release process

### Initial repository settings

Push the small source tree first (including `rail_network.py`, tests and `.github/`); do **not** push locally generated data. `main` is the default branch. CI `Validate builder` runs network-free unit checks on pushes/PRs. Once the check appears, Settings → Rules → Rulesets (or Branches): protect `main`, require pull requests and the actual `Validate builder` test check, block force-push/deletion. Use required human approvals for code changes if there is another maintainer, not for routine scheduled dataset builds. Protect the builder/workflows from untrusted changes; do not grant untrusted collaborators repository write/release access (workflow conditions alone cannot constrain a repository writer). Restrict `data-*` tag changes and enable immutable releases where supported; ensure the authorized Actions publishing identity can create tags/releases without allowing arbitrary retagging. Do not move published tags.

Settings → Actions → General: enable GitHub-authored actions, default `GITHUB_TOKEN` read-only. The candidate job has read permission only; only the gated publication job explicitly requests `contents: write`. Create environment `journey-data-production` in Settings → Environments, restrict deployment branches to protected `main`. If available, use required reviewers while qualifying publication; to permit automatic publication later, remove per-run review only after the actual source/model/coverage gates are approved. Check plan/environment support and the repository/org permissions. This is not an instruction to disable security gates to get a green build. Do not enable PR creation/approval permission for Actions. No LTA, OneMap or personal GitHub secrets needed.

### First build and later publishing

1. Manually run **Build Journey data** from `main`, `publish=false` (default). It fetches inputs, builds only changed generations, validates and prints a compact manifest summary in Actions. It is read-only; no raw feeds, large graph, Actions artifact uploads or releases. Leave all three variables unset initially.
2. Review source redistribution permissions (LTA, SG-Rail-Data upstream facts, OSM ODbL), physical/model/coverage evidence and schema/consumer compatibility. Only after approval set repository variable `SG_JOURNEY_PUBLICATION_APPROVED=true` under Settings → Secrets and variables → Actions → Variables. Then dispatch `publish=true` on protected `main`, which runs in the restricted production environment. A full compatible build is required. Do not enable the variable solely because unit tests pass. Unlike candidate validation, this job creates a new GitHub release using the scoped ephemeral token.
3. Optional scheduled execution: set `SG_JOURNEY_AUTO_BUILD=true` for weekly checks; set `SG_JOURNEY_AUTO_PUBLISH=true` *only* once automated release review/coverage gates are accepted. Otherwise schedule produces a read-only summary. No station/timetable manual review for unchanged compatible topology. GitHub release `data-<generationID>` carries all four files together; no moving raw binary path. An authorized compatible generation can be reused without a new build. Workflow has a 30-minute runner budget; no custom runners or paid storage. Standard hosted public-repo runners are ordinarily included; private repos use account/organization limits. Check usage/billing policy before enabling schedule. Repository code may be public or private; before public derived release/device anonymous download, confirm source rights and visibility. Do not embed GitHub tokens on the app.

No public network polling of live arrival predictions, no personal origin/destination logs, no estimate data collected from passengers. GitHub/source outage or incompatible input → stop current build, maintain the previous release. Mobile should activate only a fully verified compatible generation; clean install without one can browse the bundled reference, but cannot invent routes. `data.oculis.vision` remains the existing GitHub redirect for rail; an optional `/journey/releases/latest` alias can later point here without R2.

## Current qualification and limitations

See [REVIEW.md](REVIEW.md) for the actual executed source/build evidence. Current LTA Train ZIP differs from the 24 November SG-Rail-Data reviewed ZIP but has an identical physical fingerprint. Automatic compatibility is implemented and the complete current-source build passed local structural validation. Publication still requires rights/model/coverage approval and remote access; no release is published. Historical and current modelled costs are not physical passenger qualification. The first two GitHub read-only candidate builds failed during OTP 2.8.1 graph startup; the second log identifies turn-restriction processing as the last reported graph-build stage. The 2.9.0 / Java 25 replacement passed a full current-source Linux ARM64 container build and unchanged-source recheck. GitHub's own AMD64 runner must still complete a read-only candidate after the fix is merged. The native solver and app-side updater still need integration; do not claim multi-bus operational support from these generated artifacts.
