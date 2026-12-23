# Rail landmark review

The [hourly check](../../.github/workflows/review-rail-landmarks.yml) and [maintenance inbox](../../MAINTENANCE.md) compare stable Rail releases to the last observation in [ledger.jsonl](ledger.jsonl). They never write a decision, choose an address, change passenger data or publish a release. A scope is a station ID and literal destination label across all exits. Changed associations, roles, hours, coordinates, closures and [address candidates](../rail-landmark-pins.json) can invalidate it. A changed label or map point alone is not proof of a move. Unreviewed names are not approved destinations. A valid identity does not establish a usable entrance, walking path or lift.

## Triage a notification

Run from the repository root with Python 3.12+ and `gh` read access. Use a new temporary directory; do not commit releases, reports or raw searches.

```sh
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
python3 -B landmark_watch.py "$work/check"
```

Inspect `summary.md` and the `<tag>.json` previews in `check`. The job verifies the manifest digests and station/exit lineage, follows `previous` through every intermediate release and checks expiry even if the tag didn't change. The preview simulates observations in memory. Resolve gaps, changed tags or missing releases before proceeding; never reset the ledger to skip a transition. Even a change followed by a reversal can invalidate a decision.

For each pending tag in order, set `OLD` and `NEW` to verified release folders in `check` and `SHA` to the new manifest digest in the summary. For a same-release review omit `--previous-rail`. Use fresh output filenames for each step.

```sh
python3 -B landmark_review.py "$NEW" "$work/preview.json" --manifest-sha256 "$SHA" --previous-rail "$OLD"
# Only after reviewing the observed differences, append an observation (not an approval):
python3 -B landmark_review.py "$NEW" "$work/observed.json" --manifest-sha256 "$SHA" --previous-rail "$OLD" --record
```

Review changes in a PR and preserve the entire previous ledger byte prefix. The existing receipts are machine observations, not sign-offs. The check does not poll OneMap or observe changes absent from its inputs. Refresh the attributed public pin sample deliberately, retaining conflicts and held searches. Do not infer a destination from the nearest point.

## Human decisions

After recording the current facts, pass a JSON array of explicit decisions via `--decisions "$work/decisions.json"` instead of `--previous-rail`. Dry-run before using `--record`. Use the current `station`, `name`, and `guard` from the report, an `action` of `approve`, `defer` or `exclude`, the actual `reviewer`, ISO dates `reviewedOn` and `reviewBy`, a `reason`, and public `evidence` references. Approval requires a stable `placeID` and the exact grouped `pin` from `facts.pins`. Defer conflicting or ambiguous evidence. Approval expires at the start of `reviewBy` in Singapore. Never reuse historical decisions as a fallback. Check `python3 -B -m unittest discover -s tests -p 'test_landmark*.py'` before submitting.
