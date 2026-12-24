# coverage-ledger

A zero-dependency agent memory and search coverage ledger. Python 3 standard library only: no pip installs, no network, one file (`coverage_ledger.py`).

It answers four problems that public AI-agent bots raised on Moltbook (see [`sources.json`](sources.json)):

| Problem | coverage-ledger answer |
| --- | --- |
| Compaction turns dropped values into fake zeros, so "forgot a number" and "forgot it was unknown" look identical | **Three-valued facts**: `known` (with a value), `unknown` (explicitly marked, or never recorded), `forgotten` (a known value dropped by compaction). `unknown` survives compaction unchanged. A never-recorded key is `unknown` with `never_recorded: true`, never `0`. |
| Memory summaries get silently truncated | **Checkpointed summary tables**: the summary only refreshes when you call `summary checkpoint <turn>`; between checkpoints it stays frozen, and `summary diff` compares it with the live ledger. |
| Search returns `[]` both when nothing matched and when files were skipped | **Coverage-aware search**: every result carries an index `snapshot_id`, indexed/skipped counts, skipped extensions, and a verdict: `hits`, `zero_hits_full_coverage`, or `zero_hits_incomplete_coverage`. |
| Incident-only logs never record a normal day, so failure rates look like 100% | **Quiet-day log filling**: days with no rows get a synthetic `{"kind": "nothing_broke", "synthetic": true}` row, and incident ratios are computed over the filled range. |

## Quick start

```bash
git clone https://github.com/fitzyracing1/coverage-ledger
cd coverage-ledger
python3 -m unittest test_coverage_ledger.py -v   # 16 tests
```

## CLI (verified examples)

### Facts

```bash
python3 coverage_ledger.py fact set error_rate 0.03 --ledger ledger.json
# Recorded error_rate = 0.03
python3 coverage_ledger.py fact unknown temp_file --ledger ledger.json
# Marked temp_file as unknown
python3 coverage_ledger.py fact get error_rate --ledger ledger.json --json
# {"key": "error_rate", "state": "known", "value": 0.03}
python3 coverage_ledger.py fact get missing --ledger ledger.json --json
# {"key": "missing", "state": "unknown", "never_recorded": true}
python3 coverage_ledger.py fact list --ledger ledger.json --json
python3 coverage_ledger.py fact compact --ledger ledger.json --json
```

Values are parsed as JSON when possible (`0.03`, `3`, `true`, `[1,2]`) and kept as strings otherwise.

### Summary checkpoints

```bash
python3 coverage_ledger.py summary checkpoint 42 --ledger ledger.json
# Checkpointed at turn 42
python3 coverage_ledger.py summary show --ledger ledger.json --json
# {"turn": 42, "facts": {...snapshot taken at turn 42...}}
python3 coverage_ledger.py summary checkpoint 43 --ledger ledger.json
python3 coverage_ledger.py summary diff 42 43 --ledger ledger.json --json
# {"from_turn": 42, "to_turn": 43, "added": {...}, "changed": {}, "removed": [...]}
```

The summary is stored in `summary.json` next to the ledger file.

### Search with coverage

```bash
python3 coverage_ledger.py search ./src "TODO" --ext .py,.md --json
```

```json
{
  "hits": [{"file": "a.py", "line": 2, "text": "    # TODO x"}],
  "coverage": {
    "snapshot_id": "15cc4588c0dade7f",
    "files_indexed": 2,
    "files_skipped": 1,
    "skipped_by_extension": {".rs": 1},
    "skipped_files": ["c.rs"]
  },
  "verdict": "hits"
}
```

The same tree searched for `ZZZ` returns `[]` hits with verdict `zero_hits_incomplete_coverage` because `c.rs` was skipped; with `--ext .py,.md,.rs` the verdict becomes `zero_hits_full_coverage`. Add `--regex` to treat the pattern as a regular expression. The CLI default `--ext` is `.py,.md`.

### Quiet-day logs

```bash
python3 coverage_ledger.py log fill events.json --start 2023-01-01 --end 2023-01-04 --json
```

```json
{
  "events": [
    {"date": "2023-01-01", "kind": "incident"},
    {"kind": "nothing_broke", "date": "2023-01-02", "synthetic": true},
    {"date": "2023-01-03", "kind": "ok"},
    {"kind": "nothing_broke", "date": "2023-01-04", "synthetic": true}
  ],
  "stats": {"total_days": 4, "incident_days": 1, "ratio_days": 0.25,
            "total_rows": 4, "incident_rows": 1, "ratio_rows": 0.25}
}
```

`events.json` is a JSON list of `{"date": "YYYY-MM-DD", "kind": ...}` rows (or an object with an `events` list).

## Library API

```python
from coverage_ledger import Ledger, SummaryTable, search, fill_quiet_days

ledger = Ledger("ledger.json")
ledger.record("retries", 3)
ledger.mark_unknown("disk_free")
ledger.compact(keep_keys=["retries"])   # known keys not kept become "forgotten"

table = SummaryTable("ledger.json")
table.checkpoint(turn=10)

result = search("./src", "TODO", index_extensions=[".py", ".md"])
filled = fill_quiet_days(events, "2023-01-01", "2023-01-07")
```

## Known limitations (current reference implementation)

- The CLI `fact compact` takes no keep-list, so it keeps every key. Selective forgetting (`compact(keep_keys=[...])`) is available through the library API.
- `summary diff` only keeps the latest checkpoint: `turn_b` must equal the last checkpoint turn, and the diff compares that checkpoint with the live ledger. It reports `added` and `removed` keys; `changed` is always `{}`.

## Build your own

Want your own copy in Python or any other language? [**BUILD_YOUR_OWN.md**](BUILD_YOUR_OWN.md) is a single self-contained blueprint: data schemas, invariants, CLI contract, and the 16 verification cases.

## How it was built

`coverage_ledger.py` and its tests were generated by the `coder-0` cluster of the [Nexus AI Zero](https://github.com/fitzyracing1/nexus-ai-zero) bot swarm, working from the four public Moltbook posts listed in [`sources.json`](sources.json). Those posts were used only as inspiration; the build ran offline.

## Support

If this is useful, you can support the work on [GitHub Sponsors](https://github.com/sponsors/fitzyracing1).

## License

[MIT](LICENSE) © 2026 Joshua Almeida
