"""Turn raw bench results into tables: one row per run, or medians over repeats.

Usage:
    python3 tables.py runs SWEEP.jsonl      one row per run (sweeps 1-4 and 5)
    python3 tables.py repeats SWEEP.jsonl   median and range per configuration (sweep 5 on)
    python3 tables.py pairs SWEEP.jsonl     decoder beside an encoder process (sweep 3)
    python3 tables.py contention SWEEP_DIR  decoder slowdown per co-runner (sweep 6)
Only the standard library; raw files are read, never changed.
"""

import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

RUN_HEADER = (
    f"{'sink':15} {'thr':>3} {'pace':4} {'dep':>3} {'options':28} {'n':>5} {'fps':>6} {'cores':>5} "
    f"{'2nd':>5} {'ms/pic':>6} | {'dec':>5} {'copy':>5} {'enc':>5} | {'ivcs':>5} {'rss':>5} {'dma':>7}"
)


def runs_of(path: Path) -> list[dict]:
    """Every line of a JSONL file, unwrapping sweep-5 style records into their run."""
    records = []
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        records.append(record)
    return records


def run_row(run: dict) -> str:
    """One bench result as a table row."""
    bench, stages = run["bench"], run["stages"]
    dma = f"{run['dma_peak']}/{run['dma_made']}" if run.get("dma_made") else ""
    options = ",".join(bench.get("decoder_options", []))
    return (
        f"{bench['sink']:15} {bench['thread_count']:>3} {'y' if bench['paced'] else '':4} {bench['depth']:>3} "
        f"{options:28} {run['pictures']:>5} {run['fps']:6.1f} {run['cores']:5.2f} {run['second_cores']:5.2f} "
        f"{run['cpu_ms_per_picture']:6.1f} | {stages['decode_ms']:5.1f} {stages['copy_ms']:5.1f} "
        f"{stages['encode_ms']:5.1f} | {run['involuntary_switches']:5.1f} {run['peak_rss_mib']:5.0f} {dma:>7}"
    )


def show_runs(path: Path) -> None:
    """One row per run, failures included."""
    print(RUN_HEADER)
    for record in runs_of(path):
        run = record.get("run", record)
        if "bench" not in run:
            print("NOT A RUN:", json.dumps(record)[:160])
            continue
        print(run_row(run))


def show_pairs(path: Path) -> None:
    """Sweep 3: the decoder's cost beside each encoder process."""
    print(f"{'pair':32} {'dec fps':>7} {'cores':>5} {'ms/pic':>6} | {'enc fps':>7} {'cores':>5} | clocks")
    for record in runs_of(path):
        decoder, encoder = record["decoder"], record.get("encoder")
        side = f"{encoder['fps']:7.1f} {encoder['cores']:5.2f}" if encoder else f"{'-':>7} {'-':>5}"
        print(
            f"{record['pair']:32} {decoder['fps']:7.1f} {decoder['cores']:5.2f} "
            f"{decoder['cpu_ms_per_picture']:6.1f} | {side} | {record.get('clocks', '')[:70]}"
        )


def spread(values: list[float]) -> str:
    """Median, range and relative spread of `values`."""
    middle = statistics.median(values)
    relative = (max(values) - min(values)) / middle * 100 if middle else 0.0
    return f"{middle:7.1f} [{min(values):6.1f}-{max(values):6.1f}] {relative:4.1f}%"


def show_repeats(path: Path) -> None:
    """Median and range per configuration, with failures counted."""
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    failed: dict[tuple[str, str], int] = defaultdict(int)
    loads: dict[tuple[str, str], list[float]] = defaultdict(list)
    for record in runs_of(path):
        key = (record.get("clip", "?"), record.get("args", "?"))
        loads[key].append(float(record.get("before", {}).get("load1", "nan")))
        run = record.get("run", {})
        if "fps" in run:
            groups[key].append(run)
        else:
            failed[key] += 1
    print(
        f"{'clip':22} {'args':58} {'n':>2} {'fail':>4} | {'fps median [range] spread':34} | "
        f"{'CPU ms/picture':34} | {'cores':>5} | load1"
    )
    for key in sorted(set(groups) | set(failed)):
        runs = groups.get(key, [])
        if not runs:
            print(f"{key[0]:22} {key[1]:58} {0:>2} {failed[key]:>4} | all failed")
            continue
        print(
            f"{key[0]:22} {key[1]:58} {len(runs):>2} {failed[key]:>4} | {spread([r['fps'] for r in runs])} | "
            f"{spread([r['cpu_ms_per_picture'] for r in runs])} | "
            f"{statistics.median(r['cores'] for r in runs):5.2f} | {statistics.median(loads[key]):.2f}"
        )


def median_or_zero(values: list[float]) -> float:
    """The median of `values`, or 0 when there are none."""
    return statistics.median(values) if values else 0.0


def irq_total(path: Path) -> int:
    """Sum of all per-CPU interrupt counts in a /proc/interrupts snapshot."""
    total = 0
    lines = path.read_text().splitlines()
    cpus = len(lines[0].split()) if lines else 0
    for line in lines[1:]:
        fields = line.split()[1 : 1 + cpus]
        total += sum(int(field) for field in fields if field.isdigit())
    return total


def trial(folder: Path) -> dict | None:
    """One sweep-6 trial folder: co-runner, decoder result, interrupts, clocks."""
    parts = folder.name.split("-")
    if len(parts) < 4 or not (folder / "decoder.json").exists():
        return None
    text = (folder / "decoder.json").read_text().strip()
    if not text:
        return {"co": "-".join(parts[1:-2]), "threads": parts[-2].lstrip("t"), "failed": True}
    decoder = json.loads(text)
    corunner_text = (folder / "corunner.json").read_text().strip() if (folder / "corunner.json").exists() else ""
    corunner = json.loads(corunner_text) if corunner_text.startswith("{") else {}
    irq = irq_total(folder / "irq-after.txt") - irq_total(folder / "irq-before.txt")
    clocks = [line.split() for line in (folder / "clocks.txt").read_text().splitlines() if line.strip()]
    return {
        "co": "-".join(parts[1:-2]),
        "threads": parts[-2].lstrip("t"),
        "decoder": decoder,
        "corunner": corunner,
        "irq_per_s": irq / decoder["wall"] if decoder["wall"] else 0.0,
        "clocks": clocks,
    }


def show_contention(folder: Path) -> None:
    """Decoder cost per co-runner, against the no-co-runner baseline of the same threading."""
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for sub in sorted(path for path in folder.iterdir() if path.is_dir()):
        found = trial(sub)
        if found:
            groups[(found["threads"], found["co"])].append(found)
    base = {
        threads: statistics.median(t["decoder"]["cpu_ms_per_picture"] for t in trials if "decoder" in t)
        for (threads, co), trials in groups.items()
        if co == "none"
    }
    print(
        f"{'dec':4} {'co-runner':10} {'n':>2} | {'decoder fps [range]':28} | {'CPU ms/picture [range]':28} | "
        f"{'slowdown':>8} | {'co MiB/s or fps':>15} {'co cores':>8} | {'irq/s':>7} | "
        "clocks seen, MHz (arm core h264 isp v3d)"
    )
    for (threads, co), trials in sorted(groups.items()):
        ok = [t for t in trials if "decoder" in t]
        if not ok:
            print(f"{threads:4} {co:10} all failed")
            continue
        cost = statistics.median(t["decoder"]["cpu_ms_per_picture"] for t in ok)
        slowdown = (cost / base[threads] - 1) * 100 if base.get(threads) else float("nan")
        achieved = [t["corunner"].get("copied_mib_s", t["corunner"].get("fps", 0.0)) for t in ok if t["corunner"]]
        co_cores = [t["corunner"].get("cores", 0.0) for t in ok if t["corunner"]]
        seen = sorted(
            {" ".join(str(round(int(v) / 1e6)) for v in c[1:6]) for t in ok for c in t["clocks"] if len(c) >= 6}
        )
        print(
            f"t{threads:3} {co:10} {len(ok):>2} | {spread([t['decoder']['fps'] for t in ok])} | "
            f"{spread([t['decoder']['cpu_ms_per_picture'] for t in ok])} | {slowdown:+7.0f}% | "
            f"{median_or_zero(achieved):15.1f} {median_or_zero(co_cores):8.2f} | "
            f"{statistics.median(t['irq_per_s'] for t in ok):7.0f} | {'; '.join(seen)[:60]}"
        )


def main() -> None:
    """Dispatch on the first argument."""
    modes = {"runs": show_runs, "repeats": show_repeats, "pairs": show_pairs, "contention": show_contention}
    if len(sys.argv) != 3 or sys.argv[1] not in modes:
        sys.exit(__doc__)
    mode, path = sys.argv[1], Path(sys.argv[2])
    modes[mode](path)


if __name__ == "__main__":
    main()
