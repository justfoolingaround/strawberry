"""A clock that tests move by hand."""


class Clock:
    """A callable clock a test moves by hand: set `now` to pass time."""

    def __init__(self, now: float = 100.0) -> None:
        self.now: float = now

    def __call__(self) -> float:
        return self.now
