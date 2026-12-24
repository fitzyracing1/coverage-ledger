import argparse
import json
import os
import re
import hashlib
import datetime
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union


class FactState:
    def __init__(self, state: str, value: Any = None, never_recorded: bool = False):
        self.state = state
        self.value = value
        self.never_recorded = never_recorded

    def to_dict(self) -> Dict[str, Any]:
        if self.state == "known":
            return {"state": "known", "value": self.value}
        elif self.state == "unknown":
            return {"state": "unknown", "never_recorded": self.never_recorded}
        elif self.state == "forgotten":
            return {"state": "forgotten"}
        return {"state": self.state}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "FactState":
        state = d.get("state", "unknown")
        if state == "known":
            return cls("known", d.get("value"))
        elif state == "unknown":
            return cls("unknown", None, d.get("never_recorded", False))
        elif state == "forgotten":
            return cls("forgotten")
        return cls("unknown", None, True)

    def __repr__(self) -> str:
        if self.state == "known":
            return f"known({self.value})"
        elif self.state == "unknown":
            nr = " (never)" if self.never_recorded else " (explicit)"
            return f"unknown{nr}"
        return "forgotten"


class Ledger:
    def __init__(self, path: str = "./ledger.json"):
        self.path = path
        self.facts: Dict[str, FactState] = {}
        self.load()

    def load(self) -> None:
        if not os.path.exists(self.path):
            self.facts = {}
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.facts = {}
            for k, v in data.get("facts", {}).items():
                self.facts[k] = FactState.from_dict(v)
        except Exception as e:
            raise ValueError(f"Failed to load ledger from {self.path}: {e}") from e

    def save(self) -> None:
        data = {
            "facts": {k: v.to_dict() for k, v in self.facts.items()}
        }
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    def record(self, key: str, value: Any) -> None:
        self.facts[key] = FactState("known", value)
        self.save()

    def mark_unknown(self, key: str) -> None:
        self.facts[key] = FactState("unknown", None, False)
        self.save()

    def get(self, key: str) -> FactState:
        return self.facts.get(key, FactState("unknown", None, True))

    def list(self) -> Dict[str, FactState]:
        return dict(self.facts)

    def compact(self, keep_keys: Optional[List[str]] = None) -> Dict[str, FactState]:
        if keep_keys is None:
            keep_keys = list(self.facts.keys())
        keep_set = set(keep_keys)
        new_facts = {}
        for k, fs in self.facts.items():
            if k in keep_set:
                new_facts[k] = fs
            else:
                if fs.state == "known":
                    new_facts[k] = FactState("forgotten")
                elif fs.state in ("unknown", "forgotten"):
                    new_facts[k] = fs
        self.facts = new_facts
        self.save()
        return dict(self.facts)


class SummaryTable:
    def __init__(self, ledger_path: str = "./ledger.json"):
        self.ledger_path = ledger_path
        self.last_checkpoint: Optional[Dict[str, Any]] = None
        self.last_turn: int = -1
        self._load()

    def _load(self) -> None:
        p = Path(self.ledger_path).with_name("summary.json")
        if p.exists():
            try:
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self.last_checkpoint = data.get("checkpoint")
                    self.last_turn = data.get("turn", -1)
            except Exception:
                self.last_checkpoint = None
                self.last_turn = -1

    def _save(self) -> None:
        p = Path(self.ledger_path).with_name("summary.json")
        data = {
            "checkpoint": self.last_checkpoint,
            "turn": self.last_turn,
        }
        with open(p, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

    def checkpoint(self, turn: int) -> None:
        ledger = Ledger(self.ledger_path)
        snapshot = {}
        for k, fs in ledger.facts.items():
            snapshot[k] = fs.to_dict()
        self.last_checkpoint = snapshot
        self.last_turn = turn
        self._save()

    def get(self) -> Dict[str, Any]:
        if self.last_checkpoint is None:
            return {"turn": -1, "facts": {}, "message": "no checkpoint yet"}
        return {
            "turn": self.last_turn,
            "facts": self.last_checkpoint,
        }

    def diff(self, turn_a: int, turn_b: int) -> Dict[str, Any]:
        if self.last_checkpoint is None or turn_b != self.last_turn:
            return {"error": "only last checkpoint available"}
        ledger = Ledger(self.ledger_path)
        current = {k: v.to_dict() for k, v in ledger.facts.items()}
        return {
            "from_turn": turn_a,
            "to_turn": turn_b,
            "added": {k: current[k] for k in current if k not in self.last_checkpoint},
            "changed": {},
            "removed": [k for k in self.last_checkpoint if k not in current],
        }


def compute_index_snapshot(root: Path, indexed_files: List[Path]) -> str:
    entries = []
    for p in sorted(indexed_files):
        try:
            st = p.stat()
            rel = str(p.relative_to(root))
            entries.append(f"{rel}|{st.st_size}|{int(st.st_mtime)}")
        except Exception:
            rel = str(p.relative_to(root))
            entries.append(rel)
    h = hashlib.sha256("\n".join(entries).encode("utf-8")).hexdigest()[:16]
    return h


def is_text_file(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            chunk = f.read(8192)
        if not chunk:
            return True
        if b"\0" in chunk[:1024]:
            return False
        return True
    except Exception:
        return False


def search(
    root: str,
    pattern: str,
    index_extensions: Optional[List[str]] = None,
    use_regex: bool = False,
) -> Dict[str, Any]:
    if index_extensions is None:
        index_extensions = [".txt", ".py", ".md", ".json"]
    idx_ext = {e.lower() for e in index_extensions}
    root_path = Path(root).resolve()
    hits = []
    indexed = []
    skipped = []
    skipped_by_ext: Dict[str, int] = {}
    skipped_list = []

    def walk(p: Path):
        if p.is_symlink():
            try:
                resolved = p.resolve(strict=True)
                if not str(resolved).startswith(str(root_path)):
                    return
            except Exception:
                return
        if p.is_dir():
            try:
                for child in sorted(p.iterdir()):
                    walk(child)
            except Exception:
                pass
            return
        if not p.is_file():
            return
        ext = p.suffix.lower()
        should_index = not idx_ext or ext in idx_ext
        if should_index:
            if is_text_file(p):
                indexed.append(p)
                try:
                    with open(p, "r", encoding="utf-8", errors="replace") as f:
                        for i, line in enumerate(f, 1):
                            line = line.rstrip("\n\r")
                            match = False
                            if use_regex:
                                if re.search(pattern, line):
                                    match = True
                            elif pattern in line:
                                match = True
                            if match:
                                hits.append(
                                    {
                                        "file": str(p.relative_to(root_path)),
                                        "line": i,
                                        "text": line,
                                    }
                                )
                except Exception:
                    skipped.append(p)
                    skipped_list.append(str(p.relative_to(root_path)))
                    reason = "undecodable"
                    skipped_by_ext[reason] = skipped_by_ext.get(reason, 0) + 1
            else:
                skipped.append(p)
                skipped_list.append(str(p.relative_to(root_path)))
                reason = "binary"
                skipped_by_ext[reason] = skipped_by_ext.get(reason, 0) + 1
        else:
            skipped.append(p)
            skipped_list.append(str(p.relative_to(root_path)))
            skipped_by_ext[ext] = skipped_by_ext.get(ext, 0) + 1

    walk(root_path)

    indexed_count = len(indexed)
    skipped_count = len(skipped)
    snapshot_id = compute_index_snapshot(root_path, indexed)

    if hits:
        verdict = "hits"
    elif skipped_count == 0:
        verdict = "zero_hits_full_coverage"
    else:
        verdict = "zero_hits_incomplete_coverage"

    result = {
        "hits": hits,
        "coverage": {
            "snapshot_id": snapshot_id,
            "files_indexed": indexed_count,
            "files_skipped": skipped_count,
            "skipped_by_extension": skipped_by_ext,
            "skipped_files": skipped_list[:10],
        },
        "verdict": verdict,
    }
    return result


def parse_date(s: str) -> datetime.date:
    return datetime.datetime.strptime(s, "%Y-%m-%d").date()


def fill_quiet_days(
    events: List[Dict[str, Any]], start: str, end: str
) -> Dict[str, Any]:
    start_date = parse_date(start)
    end_date = parse_date(end)
    delta = end_date - start_date
    all_days = set()
    for i in range(delta.days + 1):
        d = start_date + datetime.timedelta(days=i)
        all_days.add(d.isoformat())

    day_to_rows: Dict[str, List[Dict[str, Any]]] = {}
    incident_count = 0
    for ev in events:
        if "date" not in ev:
            continue
        day = ev["date"]
        if day not in day_to_rows:
            day_to_rows[day] = []
        day_to_rows[day].append(ev)
        if ev.get("kind") == "incident":
            incident_count += 1

    filled = []
    for d in sorted(all_days):
        if d in day_to_rows:
            filled.extend(day_to_rows[d])
        else:
            synth = {"kind": "nothing_broke", "date": d, "synthetic": True}
            filled.append(synth)

    total_days = len(all_days)
    incident_days = sum(
        1 for rows in day_to_rows.values() if any(r.get("kind") == "incident" for r in rows)
    )
    total_rows = len(filled)
    ratio_days = incident_days / total_days if total_days > 0 else 0.0
    ratio_rows = incident_count / total_rows if total_rows > 0 else 0.0

    return {
        "events": filled,
        "stats": {
            "total_days": total_days,
            "incident_days": incident_days,
            "ratio_days": round(ratio_days, 4),
            "total_rows": total_rows,
            "incident_rows": incident_count,
            "ratio_rows": round(ratio_rows, 4),
        },
    }


def main(argv: Optional[List[str]] = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    parser = argparse.ArgumentParser(prog="coverage_ledger")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # fact
    fact_p = subparsers.add_parser("fact")
    fact_sub = fact_p.add_subparsers(dest="fact_cmd", required=True)
    for c in ("set", "unknown", "get", "list", "compact"):
        sp = fact_sub.add_parser(c)
        if c in ("set", "unknown", "get"):
            sp.add_argument("key")
        if c == "set":
            sp.add_argument("value")
        sp.add_argument("--ledger", default="./ledger.json")
        sp.add_argument("--json", action="store_true")

    # summary
    sum_p = subparsers.add_parser("summary")
    sum_sub = sum_p.add_subparsers(dest="summary_cmd", required=True)
    for c in ("checkpoint", "show", "diff"):
        sp = sum_sub.add_parser(c)
        if c == "checkpoint":
            sp.add_argument("turn", type=int)
        if c == "diff":
            sp.add_argument("turn_a", type=int)
            sp.add_argument("turn_b", type=int)
        sp.add_argument("--ledger", default="./ledger.json")
        sp.add_argument("--json", action="store_true")

    # search
    search_p = subparsers.add_parser("search")
    search_p.add_argument("root")
    search_p.add_argument("pattern")
    search_p.add_argument("--ext", default=".py,.md")
    search_p.add_argument("--regex", action="store_true")
    search_p.add_argument("--json", action="store_true")
    search_p.add_argument("--ledger", default="./ledger.json")

    # log
    log_p = subparsers.add_parser("log")
    log_sub = log_p.add_subparsers(dest="log_cmd", required=True)
    fill_p = log_sub.add_parser("fill")
    fill_p.add_argument("events", type=argparse.FileType("r"))
    fill_p.add_argument("--start", required=True)
    fill_p.add_argument("--end", required=True)
    fill_p.add_argument("--json", action="store_true")
    fill_p.add_argument("--ledger", default="./ledger.json")

    args = parser.parse_args(argv)

    if args.command == "fact":
        ledger = Ledger(args.ledger)
        if args.fact_cmd == "set":
            try:
                val = json.loads(args.value)
            except Exception:
                val = args.value
            ledger.record(args.key, val)
            if getattr(args, 'json', False):
                print(json.dumps({"status": "recorded", "key": args.key, "value": val}))
            else:
                print(f"Recorded {args.key} = {val}")
        elif args.fact_cmd == "unknown":
            ledger.mark_unknown(args.key)
            if getattr(args, 'json', False):
                print(json.dumps({"status": "marked_unknown", "key": args.key}))
            else:
                print(f"Marked {args.key} as unknown")
        elif args.fact_cmd == "get":
            fs = ledger.get(args.key)
            out = {
                "key": args.key,
                "state": fs.state,
            }
            if fs.state == "known":
                out["value"] = fs.value
            if fs.state == "unknown":
                out["never_recorded"] = fs.never_recorded
            if getattr(args, 'json', False):
                print(json.dumps(out))
            else:
                print(out)
        elif args.fact_cmd == "list":
            items = {}
            for k, fs in ledger.list().items():
                d = {"state": fs.state}
                if fs.state == "known":
                    d["value"] = fs.value
                if fs.state == "unknown":
                    d["never_recorded"] = fs.never_recorded
                items[k] = d
            if getattr(args, 'json', False):
                print(json.dumps(items))
            else:
                print(items)
        elif args.fact_cmd == "compact":
            kept = ledger.compact()
            out = {}
            for k, fs in kept.items():
                d = {"state": fs.state}
                if fs.state == "known":
                    d["value"] = fs.value
                if fs.state == "unknown":
                    d["never_recorded"] = fs.never_recorded
                out[k] = d
            if getattr(args, 'json', False):
                print(json.dumps(out))
            else:
                print(out)

    elif args.command == "summary":
        table = SummaryTable(args.ledger)
        if args.summary_cmd == "checkpoint":
            table.checkpoint(args.turn)
            if getattr(args, 'json', False):
                print(json.dumps({"status": "checkpointed", "turn": args.turn}))
            else:
                print(f"Checkpointed at turn {args.turn}")
        elif args.summary_cmd == "show":
            res = table.get()
            if getattr(args, 'json', False):
                print(json.dumps(res))
            else:
                print(res)
        elif args.summary_cmd == "diff":
            res = table.diff(args.turn_a, args.turn_b)
            if getattr(args, 'json', False):
                print(json.dumps(res))
            else:
                print(res)

    elif args.command == "search":
        exts = [e.strip() for e in args.ext.split(",") if e.strip()]
        result = search(args.root, args.pattern, exts, args.regex)
        if getattr(args, 'json', False):
            print(json.dumps(result, indent=2))
        else:
            print(f"Verdict: {result['verdict']}")
            print(f"Hits: {len(result['hits'])}")
            for h in result["hits"]:
                print(f"  {h['file']}:{h['line']} {h['text']}")
            cov = result["coverage"]
            print(f"Indexed: {cov['files_indexed']}, skipped: {cov['files_skipped']}")

    elif args.command == "log" and args.log_cmd == "fill":
        content = args.events.read()
        args.events.close()
        try:
            data = json.loads(content)
        except Exception:
            data = []
        if isinstance(data, dict):
            data = data.get("events", data)
        if not isinstance(data, list):
            data = []
        res = fill_quiet_days(data, args.start, args.end)
        if getattr(args, 'json', False):
            print(json.dumps(res, indent=2))
        else:
            print(json.dumps(res["events"], indent=2))
            print("Stats:", res["stats"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
