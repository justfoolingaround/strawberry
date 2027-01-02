"""Parameter sets in front of every key frame, whatever the encoder does."""

from typing import final

from strawberry_remote.core.media.codecs.specs import NalSpec


@final
class ParameterSets:
    """Hardware encoders send SPS/PPS once, alone: keep them and put them before each
    key frame, so a late viewer can start there, with one picture per packet."""

    def __init__(self, spec: NalSpec) -> None:
        self._spec: NalSpec = spec
        self._sets: dict[int, bytes] = {}

    def shape(self, nalus: list[bytes]) -> list[bytes] | None:
        """The picture's NAL units, completed; None when there is no picture."""
        spec = self._spec
        types = [spec.type(nalu) for nalu in nalus]
        for kind, nalu in zip(types, nalus, strict=True):
            if kind in spec.parameter_set_types:
                self._sets[kind] = nalu
        if not spec.vcl_types.intersection(types):
            return None
        if not spec.keyframe_types.intersection(types):
            return nalus
        missing = [
            nalu for kind, nalu in sorted(self._sets.items()) if kind not in types
        ]
        if not missing:
            return nalus
        at = 1 if types and types[0] == spec.access_unit_delimiter else 0
        return [*nalus[:at], *missing, *nalus[at:]]
