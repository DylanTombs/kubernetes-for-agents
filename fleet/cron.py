"""Cron times, five parts: minute hour day month weekday. Understands *, 5, 1-5, */10 and 1,15. Times are UTC."""
from datetime import datetime, timezone

PARTS = (("minute", 0, 59), ("hour", 0, 23), ("day", 1, 31), ("month", 1, 12), ("weekday", 0, 7))


class CronError(ValueError):
    """A time that doesn't make sense."""


def values(text: str, name: str, low: int, high: int) -> frozenset:
    out = set()
    for piece in text.split(","):
        span, _, step = piece.partition("/")
        try:
            a, b = (low, high) if span == "*" else (int(span.split("-")[0]), int(span.split("-")[-1]))
            jump = int(step) if step else 1
        except ValueError:
            raise CronError(f"can't read {name} `{text}`") from None
        if step and span != "*" and "-" not in span:
            b = high
        if not (low <= a <= b <= high and jump > 0):
            raise CronError(f"{name} `{text}` is out of range")
        out |= set(range(a, b + 1, jump))
    return frozenset(out)


class Cron:
    def __init__(self, text: str):
        fields = text.split()
        if len(fields) != 5:
            raise CronError('needs five parts, like "*/10 * * * *"')
        self.minute, self.hour, self.day, self.month, weekday = (values(f, *p) for f, p in zip(fields, PARTS))
        self.weekday = frozenset(d % 7 for d in weekday)  # 0 and 7 are both Sunday
        self.either = fields[2] != "*" and fields[4] != "*"  # cron's own rule: with both set, either one is enough

    def due(self, minute: int) -> bool:
        """Is this minute (minutes since 1970) one to run on?"""
        t = datetime.fromtimestamp(minute * 60, timezone.utc)
        day, weekday = t.day in self.day, (t.weekday() + 1) % 7 in self.weekday
        return t.minute in self.minute and t.hour in self.hour and t.month in self.month and ((day or weekday) if self.either else (day and weekday))
