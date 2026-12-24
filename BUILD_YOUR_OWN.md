# Build your own coverage-ledger

This is a self-contained blueprint. Read this one file and implement your own zero-dependency copy in Python or any language in one shot. The reference implementation is [`coverage_ledger.py`](coverage_ledger.py) (Python 3 stdlib), checked by [`test_coverage_ledger.py`](test_coverage_ledger.py).

The tool has four independent parts that share one JSON ledger file:

1. **Facts**: a three-valued fact store (`known` / `unknown` / `forgotten`).
2. **Summary**: a summary table that only refreshes at explicit checkpoints.
3. **Search**: text search that reports what it covered and what it skipped.
4. **Log**: fills quiet days in an event log so ratios are honest.

Use only your language's standard library. No network access is needed.

---

## 1. Facts

### Ledger file schema (`ledger.json`)

```json
{
  "facts": {
    "retries":    {"state": "known", "value": 3},
    "disk_free":  {"state": "unknown", "never_recorded": false},
    "old_metric": {"state": "forgotten"}
  }
}
```

- `known`: has a `value` (any JSON value).
- `unknown`: has `never_recorded`. `false` means someone explicitly marked it unknown. `true` means the key was never recorded.
- `forgotten`: a previously `known` value was dropped by compaction. It carries no value.

### Operations

| Operation | Effect |
| --- | --- |
| `record(key, value)` | Sets the key to `known` with `value`. Works from any prior state (a forgotten key can be re-recorded). |
| `mark_unknown(key)` | Sets the key to `unknown` with `never_recorded: false`. |
| `get(key)` | Returns the stored fact. If the key is absent, returns `unknown` with `never_recorded: true`. |
| `list()` | Returns all stored facts. |
| `compact(keep_keys)` | See rules below. If `keep_keys` is omitted, every key is kept. |
| `save` / `load` | Persist and reload the ledger. A missing file loads as an empty ledger. A corrupt file must raise an error, not silently reset. |

### Compaction rules (per stored key)

| Key in keep_keys? | Current state | Result |
| --- | --- | --- |
| yes | any | unchanged |
| no | `known` | becomes `forgotten` |
| no | `unknown` | stays `unknown` (never_recorded flag preserved) |
| no | `forgotten` | stays `forgotten` |

### Invariants

- **`unknown` survives compaction** in both directions: an explicit unknown never becomes `forgotten` or `0`.
- **Never-recorded is not zero**: reading an absent key returns `unknown` + `never_recorded: true`, and is distinguishable from an explicit unknown (`never_recorded: false`) and from a known `0`.
- **Forgotten is explicit**: a dropped known value is stored as `forgotten`, not deleted silently and not replaced by a default.

---

## 2. Checkpointed summary tables

### Summary file schema (`summary.json`, stored next to the ledger)

```json
{
  "checkpoint": {"retries": {"state": "known", "value": 3}},
  "turn": 42
}
```

Before any checkpoint, `checkpoint` is `null` and `turn` is `-1`.

### Operations

- `checkpoint(turn)`: copies every current fact (in its `to_dict` form) into `checkpoint`, stores `turn`, and saves.
- `show()`: returns `{"turn": t, "facts": {...}}` for the last checkpoint, or `{"turn": -1, "facts": {}, "message": "no checkpoint yet"}`.
- `diff(turn_a, turn_b)`: if there is no checkpoint or `turn_b` is not the last checkpoint turn, returns `{"error": "only last checkpoint available"}`. Otherwise compares the last checkpoint with the **live** ledger and returns `{"from_turn": turn_a, "to_turn": turn_b, "added": {keys in live but not in checkpoint}, "changed": {}, "removed": [keys in checkpoint but not in live]}`.

### Invariants

- **No silent refresh**: changing facts never changes the summary. Only an explicit `checkpoint(turn)` updates it, so readers always know which turn a summary describes.
- The summary is a structured table of facts with their states, not a truncated text blob.

---

## 3. Search with coverage

### Inputs

- `root` directory, `pattern` (substring by default, regex if requested).
- `index_extensions`: extensions to search. Library default: `.txt, .py, .md, .json`. CLI default `--ext`: `.py,.md`.

### Walk

Walk the tree recursively (children in sorted order). Skip symlinks that dangle or resolve outside `root`. For each file:

1. Extension not in `index_extensions`: skip it; count it under its lowercase extension (use `"binary"`/`"undecodable"` style reason keys only in cases 2 and 3).
2. Extension allowed but the file looks binary (a NUL byte in the first 1024 bytes of the first 8 KB): skip it with reason `"binary"`.
3. Extension allowed but unreadable: skip it with reason `"undecodable"`.
4. Otherwise index it and scan line by line (1-based line numbers). Each match is `{"file": <path relative to root>, "line": n, "text": <line without trailing newline>}`.

### Result schema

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

- `snapshot_id`: first 16 hex chars of SHA-256 over the newline-joined, sorted list of `"<relative path>|<size bytes>|<mtime seconds as int>"` for every indexed file. It identifies which index state produced the answer. Other languages may use a different stable fingerprint, but it must be deterministic for the same indexed files and change when they change.
- `skipped_files`: at most the first 10 skipped paths.

### Verdict

| Hits | Files skipped | Verdict |
| --- | --- | --- |
| ≥ 1 | any | `hits` |
| 0 | 0 | `zero_hits_full_coverage` |
| 0 | ≥ 1 | `zero_hits_incomplete_coverage` |

### Invariants

- **Skipped extensions are always reported** in `coverage`, even when there are hits.
- **Zero hits is never ambiguous**: an empty `hits` must say whether the scan was complete.
- The same tree and index settings give the same `snapshot_id`.

---

## 4. Quiet-day log filling

### Input

A list of rows `{"date": "YYYY-MM-DD", "kind": "incident" | "ok" | ...}` (or an object `{"events": [...]}`), plus an inclusive `start` and `end` date.

### Algorithm

1. Build the set of every date from `start` to `end` inclusive.
2. Group input rows by `date` (rows without `date` are ignored).
3. For each date in order: if it has rows, emit them unchanged; otherwise emit `{"kind": "nothing_broke", "date": d, "synthetic": true}`.

### Output schema

```json
{
  "events": [ ...filled rows in date order... ],
  "stats": {
    "total_days": 4,
    "incident_days": 1,
    "ratio_days": 0.25,
    "total_rows": 4,
    "incident_rows": 1,
    "ratio_rows": 0.25
  }
}
```

- `incident_days`: number of days in range with at least one `kind == "incident"` row.
- `incident_rows`: number of incident rows.
- `ratio_days = incident_days / total_days`, `ratio_rows = incident_rows / total_rows`, rounded to 4 decimals (0 if the denominator is 0).

### Invariants

- **Every day in range gets at least one row**, so a normal day is recorded instead of omitted.
- Synthetic rows are marked `"synthetic": true` so they can be told apart from real events.
- A day that already has any row (even a non-incident one) does not get a synthetic row.

---

## CLI contract

```
coverage_ledger fact set <key> <value> [--ledger PATH] [--json]
coverage_ledger fact unknown <key>     [--ledger PATH] [--json]
coverage_ledger fact get <key>         [--ledger PATH] [--json]
coverage_ledger fact list              [--ledger PATH] [--json]
coverage_ledger fact compact           [--ledger PATH] [--json]
coverage_ledger summary checkpoint <turn>        [--ledger PATH] [--json]
coverage_ledger summary show                     [--ledger PATH] [--json]
coverage_ledger summary diff <turn_a> <turn_b>   [--ledger PATH] [--json]
coverage_ledger search <root> <pattern> [--ext .py,.md] [--regex] [--json] [--ledger PATH]
coverage_ledger log fill <events.json> --start YYYY-MM-DD --end YYYY-MM-DD [--json] [--ledger PATH]
```

- Default `--ledger` is `./ledger.json`; `summary.json` lives beside it.
- `fact set` parses `<value>` as JSON when possible, otherwise keeps it as a string.
- `--json` prints machine-readable JSON; without it, output is human-readable.
- `fact get` prints `{"key", "state"}` plus `value` when known, or `never_recorded` when unknown.
- Exit code 0 on success. With no command, print usage and exit non-zero.
- Reference limitation: CLI `fact compact` passes no keep-list, so it keeps every key. You may add `--keep k1,k2` in your copy.

---

## Verification cases (16)

Implement tests for each. The reference suite is `test_coverage_ledger.py`; run it with `python3 -m unittest test_coverage_ledger.py -v`.

1. **known_unknown_forgotten**: record `a=1`, `b=2`, mark `c` unknown. `get(c)` is unknown with `never_recorded=false`; `get(z)` is never recorded. `compact(["a","c"])`: `a` known, `b` forgotten, `c` still unknown (explicit). Re-recording `b=42` makes it known with value 42.
2. **persistence**: record `x={"nested": true}`, mark `y` unknown, compact keeping `x`. Reload from disk: `x` known with nested value, `y` unknown explicit, `z` unknown never recorded.
3. **load_corrupt_raises**: a ledger file containing `not json` raises an error on load.
4. **checkpoint_table**: record `k1`, checkpoint turn 5, show has turn 5 and `k1`. Record `k2`: show still turn 5 without `k2`. Checkpoint turn 10: show has turn 10 and `k2`.
5. **checkpoint_diff**: record `a`, checkpoint 1, mark `b` unknown, checkpoint 2, `diff(1, 2)` has `from_turn` and `to_turn`.
6. **search_hits**: a `.py` file containing `world` → verdict `hits`, one hit, file `hello.py`.
7. **search_zero_full**: a `.txt` file without the pattern → `zero_hits_full_coverage`, 1 indexed, 0 skipped.
8. **search_zero_incomplete**: `code.py` plus binary `data.bin`, extensions `[".py"]` → `zero_hits_incomplete_coverage`, skipped > 0.
9. **search_regex**: regex `\berror\b` over a `.txt` log → `hits`, one hit.
10. **search_snapshot_stable**: searching the same tree twice gives the same `snapshot_id`.
11. **fill_quiet_days**: rows on 01-01 (incident, incident, ok) and 01-04 (incident), range 01-01..01-05 → total_days 5, incident_days 2, incident_rows 3, total_rows 7, ratio_rows 0.4286, 3 synthetic rows.
12. **incident_ratio_rows**: 3 incident rows on 01-01, range 01-01..01-03 → incident_rows 3, total_rows 5, ratio_rows 0.6.
13. **cli_fact**: `fact set testkey 42 --ledger F --json` then `fact get testkey --ledger F --json` → exit 0, state known, value 42.
14. **cli_search**: `search ROOT MATCHME --ext .txt --json` → exit 0, verdict `hits`, at least one hit.
15. **cli_log**: `log fill events.json --start 2023-01-01 --end 2023-01-03 --json` with one incident on 01-01 → exit 0, `stats.total_days` 3.
16. **main_no_args**: calling the CLI with no arguments exits (non-zero) with usage.

Done when all 16 pass.
