# SG Journey Data

Reproducible preprocessing for Oculis Journey. This repository generates **public network data**, not a routing server, passenger history or official bus timetable. The app keeps the last verified compatible generation and performs route search itself. No R2, database, LTA account key, OneMap account or paid storage is required for this repository.

## Repository responsibilities

| Source | Purpose |
|---|---|
| Existing Oculis LTA broker | BusStops, BusRoutes, BusServices and authenticated Rail GTFS bytes; key stays on the Worker |
| [SG-Rail-Data](https://github.com/Oculis-Navigate/SG-Rail-Data) | Reviewed canonical stations/entrances and exact GTFS alias generation |
| [BBBike Singapore](https://download.bbbike.org/osm/bbbike/Singapore/) | OSM pedestrian network (© OpenStreetMap contributors) |
| [OpenTripPlanner 2.8.1](https://www.opentripplanner.org/) | Local build-time directed walking queries; SHA-256-pinned Maven artifact |
| Oculis native app | Future compatible artifact loader, unified route-round search, actual clock/transfer revalidation and live refinements |

No source archives, OTP graph, Java runtime or generated payloads are committed to Git. The graph is built in temporary storage for preprocessing and discarded. Operational OTP hosting for dynamic start/end walking is a separate task.

## Build locally

Requirements: Python 3.9+ (standard library only), Java 21, network access to the fixed public sources above and up to 4 GiB Java heap. Use an owned temporary output directory, not the application repository or a current production graph.

```sh
python3 -m unittest discover -s tests -v
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
python3 journey_data.py build --output "$work/candidate"
python3 journey_data.py validate "$work/candidate"
```

A build stops **before producing anything** if source acquisition, the release manifest/digests, the SG-Rail-Data/GTFS compatibility join, the walking service, or artifact validation fails. It never replaces an existing output directory. An explicitly supplied `--rail-archive /path/to/exact/reviewed.zip` or `--sample-pairs 1200` is a local research input and **cannot be published**. `--osm` and `--otp-jar` permit reproducing saved public inputs (OTP digest remains mandatory); the manifest binds actual bytes. Default outdoor maximum transfer radius is 500 m; 300/800/1000 are available for separate coverage comparisons, not claims of complete network coverage.

### Artifacts

| File | Content |
|---|---|
| `manifest.json` | Schema, generation ID, exact input hashes, release version, walk profile/radius, dated acquisition, coverage/failure counts, output byte sizes and SHA-256, attribution and explicit limits |
| `nodes.json` | Sorted public identities: LTA bus stop, canonical station/exit, concrete GTFS boarding point; source coordinates and entrance hours |
| `transfer-costs.json` | Directed modeled walking edges `[fromIndex,toIndex,ceilMetres,ceilSeconds,originSnapMetres,destinationSnapMetres]`, indexing `nodes.json` |
| `bus-running-times.json` | Ordered route/sequence/stop occurrences and day-specific adjacent estimated duration, provisional spread and basis; null for unsupported segment |

Build rules:

- Bus pagination uses original authorized source, validates unique stop/route-call keys, profile joins and page acquisition ages. Preserve repeated visits and gaps; do not fill a missing call. `busSourceSHA256` hashes sorted complete raw table rows, canonical JSON UTF-8, not the app's timestamp-based cache ID. Native consumption will need a matching source semantic fingerprint/validation contract; do not compare it to an unrelated native cache digest.
- Rail station and entrance assets are verified against the release manifest and embedded Stage 1 lineage. GTFS ZIP must match the exact reviewed schedule alias hash. No parent/station-centroid guess if different. Closed entrances omitted; opening hours kept for use-time recheck. Platform IDs are not proof of a physical indoor location.
- Compute actual directed OTP `WALK` paths for Bus↔Bus/Bus↔entrance pairs within geographic radius and actual walking radius, and each entrance↔platform / platform↔platform pair within a station. Validate path duration, endpoint IDs, geometry and ≤30 m snaps, no zero-duration distinct-identity edge. No reverse-path inference, no fake bus GTFS or constant walk-speed approximation. Store costs only; selected passenger geometry must still be obtained and validated at use. Unavailable path counts do not mean inaccessible in reality, and no step-free or physical-access claim is made.
- Adjacent bus running priors use published first/last differences, reject negative/incomplete intervals, allow one valid clock, interpolate bounded wider intervals, then use same-route/day effective speed where supported. No missing operating-day invented service. These are separate from bus waiting/frequency and live `BusArrival`. Additive adjacent priors may differ from the planner's direct endpoint timing; final clock retiming and independent calibration are needed. No exact bus timetable is exported.
- Generation ID is SHA-256 of canonical source/config/builder input identity. `--previous-manifest` skips unchanged input builds. Validate all output bytes, identities, counts and source bindings before activation. Manifest `publicationCandidate` means a full non-sampled current compatible build, **not** legal permission or production readiness.

## GitHub Actions / release process

1. Push source code to the owner-created GitHub repository. `Validate builder` runs network-free unit checks on push/PR.
2. Manually run **Build Journey data** with `publish=false` (default). It fetches sources, builds only changed inputs, validates and prints a compact manifest summary. No raw feeds, large graph, or Actions artifact uploads.
3. Review source redistribution permissions (LTA, SG-Rail-Data upstream facts, OSM ODbL), physical/model/coverage evidence and schema/consumer compatibility. Only after approval set repository variable `SG_JOURNEY_PUBLICATION_APPROVED=true` under Settings → Secrets and variables → Actions → Variables. Then dispatch `publish=true` on the default reviewed branch. A full compatible build is required. Do not enable the variable solely because unit tests pass.
4. Optional scheduled execution: set `SG_JOURNEY_AUTO_BUILD=true` for weekly checks; set `SG_JOURNEY_AUTO_PUBLISH=true` *only* once automated release review/coverage gates are accepted. Otherwise schedule produces a summary only. Publication uses the ephemeral repository `GITHUB_TOKEN`; no personal credentials or shared LTA key needed. GitHub release `data-<generationID>` carries all four files together, no moving raw binary path. Enable immutable releases if available. Workflow has a 30-minute runner budget; no custom runners or paid storage. Check account Actions minute limits before enabling schedule.

No public network polling of live arrival predictions, no personal origin/destination logs, no estimate data collected from passengers. GitHub/source outage or incompatible input → stop current build, maintain the previous release. Mobile should activate only a fully verified compatible generation; clean install without one can browse the bundled reference, but cannot invent routes. `data.oculis.vision` remains the existing GitHub redirect for rail; an optional `/journey/releases/latest` alias can later point here without R2.

## Current qualification and limitations

See [REVIEW.md](REVIEW.md) for the actual executed source/build evidence. Current LTA Train ZIP does not match the existing 24 November SG-Rail-Data release; **the current full published generation is blocked until that source is reconciled**. The historical compatible qualification is not a passenger release. GitHub Actions have not been executed in the new remote repository. The native solver and app-side updater still need integration; do not claim multi-bus operational support from these generated artifacts.
