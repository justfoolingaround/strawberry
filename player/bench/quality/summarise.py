"""Summarise a skip_loop_filter.sh results folder: quality per level and drift within each GOP.

Usage: python3 summarise.py RESULTS_DIR
Reads the raw per-picture stats; PSNR/XPSNR of identical pictures (inf) are capped at 100 dB in means.
"""

import math
import re
import statistics
import sys
from pathlib import Path

LEVELS = ["noref", "bidir", "nokey", "all"]
CAP = 100.0


def column(path: Path, pattern: str) -> list[float]:
    """One value per picture from an FFmpeg stats file."""
    return [float(re.search(pattern, line).group(1)) for line in path.read_text().splitlines() if line.startswith("n:")]


def since_key(folder: Path) -> list[int]:
    """Pictures since the last key picture, for each picture in presentation order."""
    distances, distance = [], 0
    for line in (folder / "frame-types.csv").read_text().splitlines():
        if line.strip():
            distance = 0 if line.startswith("1") else distance + 1
            distances.append(distance)
    return distances


def main() -> None:
    """Print the summary table."""
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    folder = Path(sys.argv[1])
    distances = since_key(folder)
    print(f"frames={len(distances)} key pictures={distances.count(0)} longest run without one={max(distances)}")
    print(
        f"{'level':6} {'PSNR-Y mean':>11} {'p5':>6} {'min':>6} | {'SSIM-Y mean':>11} {'min':>7} | "
        f"{'XPSNR-Y mean':>12} {'min':>6} | identical"
    )
    for level in LEVELS:
        psnr = column(folder / f"{level}.psnr", r"psnr_y:(\S+)")
        ssim = column(folder / f"{level}.ssim", r"Y:(\S+)")
        xpsnr = column(folder / f"{level}.xpsnr", r"XPSNR y:\s*(\S+)")
        capped = [min(value, CAP) for value in psnr]
        finite = [value for value in psnr if math.isfinite(value)] or [math.nan]
        xfinite = [value for value in xpsnr if math.isfinite(value)] or [math.nan]
        print(
            f"{level:6} {statistics.mean(capped):11.2f} {sorted(capped)[len(capped) // 20]:6.2f} {min(finite):6.2f} | "
            f"{statistics.mean(ssim):11.4f} {min(ssim):7.4f} | "
            f"{statistics.mean(min(value, CAP) for value in xpsnr):12.2f} {min(xfinite):6.2f} | "
            f"{sum(not math.isfinite(value) for value in psnr)}"
        )
        bins: dict[int, list[float]] = {}
        for distance, value in zip(distances, capped, strict=True):
            bins.setdefault(min(distance // 60, 5), []).append(value)
        drift = "  ".join(f"{b * 60}+: {statistics.mean(values):.1f}" for b, values in sorted(bins.items()))
        print(f"   mean PSNR-Y by pictures since the last key picture: {drift}")


if __name__ == "__main__":
    main()
