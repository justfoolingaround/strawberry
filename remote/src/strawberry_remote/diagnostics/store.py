"""Keeping the last survey of this machine, and noticing when it no longer fits."""

import os
import platform
import tempfile
from pathlib import Path
from typing import final

import av
from pydantic import ValidationError

from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.probe import Survey
from strawberry_remote.core.media.probe.constants import SURVEY_VERSION

logger = get_logger("diagnostics")


def _here() -> tuple[int, str, int, str, str]:
    """What a survey depends on: the probes, the cores, PyAV and its FFmpeg."""
    version = av.library_versions.get("libavcodec", (0, 0, 0))
    return (
        SURVEY_VERSION,
        platform.machine(),
        os.cpu_count() or 1,
        av.__version__,
        ".".join(str(part) for part in version),
    )


def fits_here(survey: Survey) -> bool:
    """Whether `survey` was made here, as things are now."""
    made = (
        survey.version,
        survey.machine,
        survey.cpus,
        survey.pyav,
        survey.libavcodec,
    )
    return made == _here()


@final
class DeviceStore:
    """The survey file; `None` keeps it in memory only (tests, incognito use)."""

    def __init__(self, path: Path | None) -> None:
        self.path: Path | None = path
        self._memory: Survey | None = None

    def load(self) -> Survey | None:
        """The stored survey, if there is one and it still describes this machine."""
        if self.path is None:
            return self._memory
        try:
            survey = Survey.model_validate_json(self.path.read_bytes())
        except FileNotFoundError:
            logger.debug("no device survey saved yet")
            return None
        except (OSError, ValidationError) as exc:
            logger.warning(
                "the saved device survey is unreadable ({}); ignoring it", exc
            )
            return None
        if not fits_here(survey):
            logger.info("the saved device survey is from other software; run it again")
            return None
        return survey

    def save(self, survey: Survey) -> None:
        """Replace the stored survey in one step, so a crash leaves the old one."""
        self._memory = survey
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        written = Path(name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                _ = out.write(survey.model_dump_json(indent=1))
            _ = written.replace(self.path)
        except BaseException:
            written.unlink(missing_ok=True)
            raise
