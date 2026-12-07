# Initial builder qualification

6 December 2026. Local sibling repository created from the owner's empty `SG-Journey-Data` directory. No remote release/commit/push, no secret access, no source or model licence asserted. Existing application code and SG-Rail-Data repository unchanged. Native integration and production release are separate.

## Executed checks

- `python3 -m unittest discover -s tests -v`: 6/6 network-free tests passed, covering positive/single/zero/negative/midnight/missing-day and gap handling, route/stop deduplication, directed pair domain, path shape/snap/GTFS identity, exact rail ZIP and exit lineage rejection, manifest/digest/count and publication provenance validation.
- Existing LTA broker after owner deployment: credential-free `node smoke.mjs https://oculis-bus.oculis-dev.workers.dev` from the application broker directory returned **10/10 HTTP 200 with valid envelope/framing/acquisition timestamps**, including 3.65 MB Train GTFS and 15-byte realtime messages. This is transport qualification, not evidence of current real disruptions or availability of every facility.
- Actual latest SG-Rail-Data tag `data-v2026.11.24.1`, manifest SHA-256 `36eb0d13d4c6a231b90b0436d4cec06a9c1c5cc83ecae7933225aa0d33de9803`, expects LTA ZIP `7a4f56076869e1c71d4019d34b23cec90fe0137d1a729967c66bfc8c18793d7f`. Current authenticated LTA broker returned ZIP `59357f69cad7fe56a1fb9fbd78f7741d4011e357430713442cc776db6505513c`. The original live source gate rejected this mismatch before building a graph or fetching every Bus page. A different digest need not mean changed physical stops; see the implemented network-fingerprint follow-up below. No historical release was changed. No loose name matching or ignored incompatibility.
- For reproducible development only, use the exact existing sibling archive `sg-rail-station-data/runs/20261124T043012Z-release-live/sources/lta-gtfs/GTFSScheduleTrain.zip`, verified against the published hash, **actual** new Bus reference through the deployed broker and current BBBike OSM extract. First deterministic 1,200-pair sample: 709 routed paths, 468 over radius, 15 no-path, 8 endpoint mismatches, 2.54 MB output. All assets/digests validated, publication correctly rejected. Then a full independent 500m build, no sampling:

| Measurement | Actual result |
|---|---:|
| Bus stops | 5,210 |
| Bus route patterns | 802 |
| Eligible rail nodes (entrances + concrete platforms) | 1,045 |
| Directed candidate pairs | 83,756 |
| Accepted directed actual modeled OTP WALK costs | 48,225 |
| Over actual walking radius | 34,243 |
| Endpoint mismatch | 536 |
| No path | 750 |
| Invalid path | 2 |
| Weekday adjacent Bus estimates / unavailable | 25,370 / 800 |
| Saturday | 21,541 / 4,629 |
| Sunday | 21,118 / 5,052 |
| Total derived bytes (3 payloads) | 3,940,103 (~3.94 MB uncompressed) |
| Wall time (including public sources, graph build and all path calls; excludes JRE acquisition) | 175.5 s |

Full build inputs and output fingerprints:

- Builder SHA `2421344cf4396dac4e9924411bad3db0fb69c1458f6519aa8d59ea9568948414`, Bus raw semantic SHA `1d6179cc821bd76e59506b3a8ec4664f9cc93f414da7a43609cadfbf90ce4589`, OSM `9840eca1fda0ed17bd13137a345e9992ee488f147c3ca851514dd80a5c157c86`, OTP JAR `8ddd736db68846c5d40797d62a6a76dde5d9e6076f23b711311fb8c5b0082749`, build config `05d795dcb38d001e7cbbac6eb0fba41c6cac02ab176d78a902bbd87446bb087f`, Temurin Java 21.0.13.1+2, graph port 19124 loopback, walk reference 24 Nov 2026 12:00 SGT. Data derived from matching historical rail release and current bus/OSM, not a common actual travel date or field survey.
- Full candidate ID `ee5305ba96b736aa20789a895cf5d06a19a7237bdaa22749eeeae99402ff90d2`; 657,048-byte nodes SHA `5e1eb0d14032c898593aec9a6a28cc2cedcdd408b361cf6943b62c4e678ecb12`, 1,416,083-byte walking cost table SHA `41814ad06b6d099f9d93217aadbb65ed06b6b53f9ba12da0d2a5839fa8cceda7`, 1,866,972-byte bus timing SHA `67b13afd7cecade6e7a4f298e8531403fe78deaeacf0ce1b178800b6e9200856`. Sample and full bus/node bytes were identical. Validation passed, `--for-publication` failed as required for explicit historical input. Graph/JRE/source bytes/all generated files removed with owned temp directories; fingerprints and summary retained rather than a bulk local archive. This is not a deployed new release or qualification of end-to-end app latency.

## Network-fingerprint follow-up

Owner requested timetable-only updates to be automatic. Shared `rail_network.py` (byte-identical with SG-Rail-Data's module) hashes stable physical stop records and used stop/line membership, not route/trip IDs/times/calendars. Old/current archive both `rail-network-v1:db607f634ad5447175c4dd1d216db2c71e54bf7d80191868e23e5ece3e3b98b2`. Actual unchanged 1,211 stops / 434 memberships. Existing November release migrates by exact reviewed ZIP hash; future published Stage 1 includes the fingerprint. `generationID` now excludes exact timetable SHA; record actual build archive in `buildRailScheduleSHA256` and walk date separately. `rail_nodes` checks actual topology and all published child/entrance identities; altered physical network still rejected. Six network-free builder tests pass after migration.

**Full current-source run**, no historical override/sample: 83,756 candidates, 48,224 accepted (34,244 over walking radius, 536 endpoint mismatch, 750 no path, 2 invalid); actual fresh train ZIP `59357f69cad7fe56a1fb9fbd78f7741d4011e357430713442cc776db6505513c`, same OSM/Bus input hashes as earlier. Weekday bus priors 25,370; node/timing bytes identical to earlier historical build; one walking edge count difference (not a claim of bit-identical graph routing across rebuilds). 3,940,075 payload bytes, 201.45 s including acquisition and graph build/calls. Generation `2453704a119c2dd7a2bbb6f51e29d227ba3b23ef958fe746b7c1dca3a1af8ada`. Builder hash (two source files) `615085b2fbf00fda8bede993a38168ddf586432e4ddb355f4237fa6e8b12a127`, transfer SHA `a6ccad432adeeb587151d2f091074ef91cf874626f276853d071c8e5dfe17d3d`. `validate --for-publication` passes structural current-source gate; no rights/physical/consumer approval implied. Reacquiring against prior manifest returned `UNCHANGED` and created no output/OTP graph. New ZIP content is provenance, not geometry generation identity. All scratch inputs/results cleaned; no data uploaded or release created.

## GitHub startup timeout follow-up

First remote read-only candidate run `47660993590` reached all source input counts, then owner supplied `Build stopped: OTP start timed out`. Prior code waited 240 seconds for the literal `Grizzly server running` log phrase and discarded the log, so this does not establish slow graph building, a logger mismatch or another root cause. Replace with a local OTP GraphQL `stops { gtfsId }` readiness query requiring every expected reviewed platform ID, ten-minute default monotonic deadline, port-in-use check, 60-second bounded progress and last 16 KiB diagnostics on any startup failure/early exit. Eight unit tests pass (new delayed-ready without log phrase, exit/timeout diagnostics and wrong graph identity checks). Actual fresh current-source local graph starts in 45.4 s, all 434 expected IDs verified; 120 directed path sample, 74 valid, 45 over-radius and 1 no-path, manifest validation passes and sample remains non-publishable. No full rebuild needed for this startup-only change; scratch cleaned. Remote rerun after PR still necessary, cause not claimed resolved on Linux/GitHub.

## Turn-restriction stall follow-up — 7 December 2026

Owner supplied complete startup logs for GitHub run `47662943303`. Java 21 installed, all 8 unit tests passed, OSM and 21,940 rail trips imported. Last progress at `14:49:09.152` UTC: `TurnRestrictionModule.java:174 Applying turn restrictions to graph`; unchanged until the 600 s readiness deadline. No JVM crash/OOM evidence, no GraphQL server yet. This is a strong match for OpenTripPlanner's [known 2.8.x freeze #6896](https://github.com/opentripplanner/OpenTripPlanner/issues/6896): graph rewrites multiply duplicated outgoing edges and vertices, with processing-order-dependent runtime. [Upstream PR #6908](https://github.com/opentripplanner/OpenTripPlanner/pull/6908) fixes the expansion and adds a regression case that previously ran for hours. It landed after our 2.8.1 pin and is present in the 2.9.0 release. No stack trace from the stuck runner, so this identifies the likely root cause, not a proven JVM trace. Extending the timeout again is not the solution.

Compared full, unsampled current-source builds in disposable Linux aarch64 containers using existing Temurin 25.0.5+8 JRE image, Python 3.14.4, 4 CPU quota, 8 GiB memory/no swap and unchanged 4 GiB Java heap. Same OSM, Bus, rail ZIP, network fingerprint, release, build-config, 500 m radius and 83,756 directed candidate pairs as the preceding 2.8.1 local benchmark:

| Measurement | 2.8.1 historical macOS | 2.9.0 Linux | 2.10.0 Linux |
|---|---:|---:|---:|
| Verified boarding IDs | 434 | 434 | 434 |
| Time until query-ready | 45.4 s (startup sample) | 30.4 s | 20.4 s |
| Accepted directed walking costs | 48,224 | 47,808 | 45,481 |
| Over walking radius | 34,244 | 34,660 | 36,987 |
| Endpoint mismatch / no path / invalid | 536 / 750 / 2 | 536 / 750 / 2 | 536 / 750 / 2 |
| Full wall time (including source and OTP JAR acquisition) | 201.45 s | 97.67 s | 71.58 s |
| Derived payload bytes | 3,940,075 | 3,927,924 | 3,859,464 |

Both upgrades passed `validate --for-publication` and a fresh unchanged-source run returned `UNCHANGED`; node and Bus prior bytes are identical to the previous model. Timing across different operating environments is not a controlled performance comparison. Select 2.9.0 as the smallest stable version containing the fix, reducing the scope of a model migration; 416 fewer in-radius paths (0.86% net), vs 2,743 fewer (5.69%) for 2.10.0. Counts alone do not establish path correctness or accessibility; exact reasons for individual distance changes remain unqualified. Do not relax the radius, endpoint validation or permissions to recover counts. 2.10.0 also introduces additional walking-safety changes; separate evaluation is needed before a further upgrade.

- 2.9.0 Maven SHA-256 `6bcd699f9a5d3f4f1ef213aa9a629ac2e808fb771fef3ba137df6c8e56f6b9ff`; builder hash `b22ec1dcf242219629ab8cdf32c99a98c414f369671420396e48a76d28e93fab`; generation `33d998fe6e9f54827619d41370955b79fa6ade88f0d7948d73c3bf1a828f4cd7`; transfer SHA `fff02a4eee1bd3ab763d22d19c6c9514df95746f541a5d528e575c00396b70d9`.
- 2.10.0 comparison only: Maven SHA-256 `5a5d1efd30b19295418ac49ad048c5f5cac341af63dd41d5e2ae5ad9e7b37885`; generation `a890d93a7bd34a794b42e712bfb6ce951d10126f20ff7e0f0719bc0a775b88fa`; transfer SHA `4d38a92dc71c5d8f990be41c2496dc432a02efc9afc31ce935db68e8569744c0`.
- Update pinned OTP JAR, version attribution, Java major and deprecated `setup-java@v4` to v5. Preserve ten-minute readiness/diagnostics and full validation; dependency digests force a new generation. No source gate, publication permission, workflow runner size, data schema or native runtime change. All owned containers and temporary data removed, no release or artifact upload. Local branch `fix/otp-turn-restriction-stall` based on current remote main. Actual GitHub Linux AMD64 read-only rerun still required.

## Next actions

- Owner configured the remote and protected `main`, pushed the initial builder and merged PR #1 (readiness diagnostics). Unit CI passed; the two manual candidate builds failed as documented above. Merge the pinned OTP / Java upgrade through a new PR, then dispatch `Build Journey data` on `main` with `publish=false`. Do not enable publication just because startup succeeds.
- Preserve read-only candidate and gated `contents: write` publication job, protected `main` and `journey-data-production` environment. Review ordinary date/calendar, station paths, day-specific priors, source rights and exact native consumer fingerprint compatibility; integrate source-bound Swift route-round planner and multi-Bus separately. GitHub outages leave last compatible version unchanged. No R2 or paid durable store.
