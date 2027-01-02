"""The survey as text, for a terminal or a support request."""

from strawberry_remote.core.media.probe import ProbeResult, Survey


def result_line(result: ProbeResult) -> str:
    """One probe: what ran, and how it went or why it did not."""
    job = result.job
    if result.ok and job.kind == "pipeline":
        told = f"{result.realtime:.2f}x real time on {result.cores:.2f} cores"
    elif result.ok and job.kind in ("encode", "decode"):
        told = f"{result.fps:.0f} fps on {result.cores:.2f} cores"
    elif result.ok:
        told = "made"
    else:
        told = f"{result.status}: {result.explanation or result.reason}"
        if result.remedy:
            told += f" (fix: {result.remedy})"
    return f"{job.label:46s} {told}"


def report(survey: Survey) -> list[str]:
    """Every probe, then the advice, with nothing private in it."""
    advice = survey.recommendation
    lines = [
        f"device: {survey.machine}, {survey.cpus} cores; PyAV {survey.pyav}, "
        + f"libavcodec {survey.libavcodec}",
        "",
        *(result_line(r) for r in survey.results if r.job.kind != "fixture"),
        "",
        f"encoder: {advice.encoder}",
        "decoders: "
        + (
            ", ".join(f"{fam} on {name}" for fam, name in advice.decoders) or "software"
        ),
        f"scaler: {advice.scale}",
        "keeps up with: "
        + (", ".join(q.point.label for q in advice.qualified) or "nothing measured"),
    ]
    if advice.prefer_codecs:
        lines.append("fetches first: " + ", ".join(advice.prefer_codecs))
    lines += [f"  {why}" for why in advice.rationale]
    return lines
