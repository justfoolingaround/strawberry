"""Stands in for the probe worker, for the supervisor's tests: behaves as the
job's encoder name says (answer, crash, hang, hang with a grandchild, garble,
answer for another job, or answer then crash)."""

import subprocess
import sys
import time
from pathlib import Path

from strawberry_remote.core.media.probe.models import ProbeJob, ProbeResult


def main() -> None:
    job = ProbeJob.model_validate_json(sys.argv[1])
    behaviour = job.encoder
    if behaviour == "answer":
        print("some chatter first")
        print(ProbeResult(job=job, status="ok", fps=99.0).model_dump_json())
    elif behaviour == "garble":
        print('{"status": "ok", "fps": "lots"}')
    elif behaviour == "stranger":
        other = job.model_copy(update={"width": job.width * 2})
        print(ProbeResult(job=other, status="ok", fps=99.0).model_dump_json())
    elif behaviour == "answer-crash":
        print(ProbeResult(job=job, status="ok", fps=99.0).model_dump_json())
        sys.stdout.flush()
        sys.stderr.write("Segmentation fault in the driver\n")
        sys.exit(139)
    elif behaviour == "crash":
        sys.stderr.write("open /dev/video11: Permission denied\n")
        sys.exit(3)
    elif behaviour == "hang":
        time.sleep(60)
    elif behaviour == "orphan":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        _ = Path(job.clip).write_text(str(child.pid))
        time.sleep(60)


if __name__ == "__main__":
    main()
