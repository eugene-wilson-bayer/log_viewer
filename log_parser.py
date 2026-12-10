"""Parse log files whose lines look like ``<timestamp> - <logger> - <LEVEL> - <message>``.

Messages may contain ANSI SGR colour codes (e.g. ``ESC[32m ... ESC[0m``). The ESC byte
itself is optional, because it is often lost when logs are copied around.
Lines that don't start with a timestamp (tracebacks, wrapped output) are treated as
continuations of the previous entry.
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass, field
from functools import cached_property, lru_cache

LINE_RE = re.compile(
    r"^(?P<timestamp>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?)"
    r" - (?P<logger>.*?) - (?P<level>[A-Za-z]+) - (?P<message>.*)$"
)

# A date and/or time typed by the user: "2026-10-16 14:05:30.250", "2026-10-16", "14:05", ...
TIME_INPUT_RE = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})?[ T]*"
    r"(?:(?P<hour>\d{1,2}):(?P<minute>\d{2})(?::(?P<second>\d{2}(?:[.,]\d+)?))?)?$"
)

# With ESC any parameter list is accepted; without it, require digits to avoid eating text like "[m".
SGR_RE = re.compile(r"\x1b\[([\d;]*)m|\[(\d+(?:;\d+)*)m")

LEVEL_ORDER = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
# Other spellings of those levels, used by other logging libraries.
LEVEL_ALIASES = {"TRACE": "DEBUG", "WARN": "WARNING", "ERR": "ERROR", "CRIT": "CRITICAL", "FATAL": "CRITICAL"}

# Palette tuned for readability on a white background.
BASIC_COLORS = ["#000000", "#cd3131", "#00a000", "#949800", "#0451a5", "#bc05bc", "#0598bc", "#555555"]
BRIGHT_COLORS = ["#666666", "#e05050", "#14ce14", "#b5ba00", "#3070d0", "#d040d0", "#20b0d0", "#a5a5a5"]


@dataclass(frozen=True)
class Style:
    fg: str | None = None
    bg: str | None = None
    bold: bool = False


@dataclass(eq=False)
class LogEntry:
    line_no: int  # 1-based line number where the entry starts
    timestamp: str
    logger: str
    level: str  # as written in the file
    raw_message: str  # may contain ANSI codes and newlines
    message: str = field(init=False)
    severity: str = field(init=False)  # level with aliases mapped to the names in LEVEL_ORDER
    time_key: str = field(init=False)  # timestamp as "YYYY-MM-DD HH:MM:SS.fff", which sorts as a string

    def __post_init__(self) -> None:
        self.message = strip_ansi(self.raw_message)
        self.severity = LEVEL_ALIASES.get(self.level, self.level)
        self.time_key = self.timestamp.replace("T", " ").replace(",", ".")

    @cached_property
    def segments(self) -> list[tuple[str, Style]]:
        """The message split into styled chunks (see parse_ansi)."""
        return parse_ansi(self.raw_message)

    @property
    def text(self) -> str:
        """The entry as a plain-text log line (without colour codes)."""
        if not self.timestamp:
            return self.message
        return f"{self.timestamp} - {self.logger} - {self.level} - {self.message}"


def parse_time_input(text: str) -> tuple[str | None, str]:
    """Parse a date and/or time typed by the user (see TIME_INPUT_RE).

    Returns (date, time) in the form used by LogEntry.time_key, to the precision given: date is
    None if only a time was given, and time is "" if only a date was given.
    Raises ValueError if text isn't a date or time.
    """
    match = TIME_INPUT_RE.match(text.strip())
    valid = bool(match and (match["date"] or match["hour"]))
    if valid and match["date"]:
        try:
            datetime.date.fromisoformat(match["date"])
        except ValueError:
            valid = False
    if valid and match["hour"]:
        valid = (int(match["hour"]) <= 23 and int(match["minute"]) <= 59
                 and (not match["second"] or int(match["second"][:2]) <= 59))
    if not valid:
        raise ValueError(f"{text.strip()!r} is not a time; use YYYY-MM-DD HH:MM:SS, HH:MM or YYYY-MM-DD")
    time = ""
    if match["hour"]:
        time = f"{int(match['hour']):02d}:{match['minute']}"
        if match["second"]:
            time += ":" + match["second"].replace(",", ".")
    return match["date"], time


def make_time_key(date: str, time: str) -> str:
    """Join a date and a (possibly empty) time from parse_time_input into a LogEntry.time_key prefix."""
    return f"{date} {time}" if time else date


def strip_ansi(text: str) -> str:
    return SGR_RE.sub("", text)


def parse_ansi(text: str) -> list[tuple[str, Style]]:
    """Split text into (chunk, style) pairs according to the SGR codes it contains."""
    segments = []
    style = Style()
    pos = 0
    for match in SGR_RE.finditer(text):
        if match.start() > pos:
            segments.append((text[pos:match.start()], style))
        params = match.group(1) if match.group(1) is not None else match.group(2)
        style = _apply_sgr(style, params)
        pos = match.end()
    if pos < len(text):
        segments.append((text[pos:], style))
    return segments


@lru_cache(maxsize=1024)
def _apply_sgr(style: Style, params: str) -> Style:
    codes = [int(p) if p else 0 for p in params.split(";")] if params else [0]
    fg, bg, bold = style.fg, style.bg, style.bold
    i = 0
    while i < len(codes):
        code = codes[i]
        if code == 0:
            fg, bg, bold = None, None, False
        elif code == 1:
            bold = True
        elif code == 22:
            bold = False
        elif 30 <= code <= 37:
            fg = BASIC_COLORS[code - 30]
        elif 90 <= code <= 97:
            fg = BRIGHT_COLORS[code - 90]
        elif code == 39:
            fg = None
        elif 40 <= code <= 47:
            bg = BASIC_COLORS[code - 40]
        elif 100 <= code <= 107:
            bg = BRIGHT_COLORS[code - 100]
        elif code == 49:
            bg = None
        elif code in (38, 48):
            color, i = _extended_color(codes, i)
            if color is not None:
                if code == 38:
                    fg = color
                else:
                    bg = color
        i += 1
    return Style(fg, bg, bold)


def _extended_color(codes: list[int], i: int) -> tuple[str | None, int]:
    """Decode ``38;5;n`` / ``38;2;r;g;b`` starting at codes[i]; return (colour, last index consumed)."""
    mode = codes[i + 1] if i + 1 < len(codes) else None
    if mode == 5 and i + 2 < len(codes):
        return _xterm_256(codes[i + 2]), i + 2
    if mode == 2 and i + 4 < len(codes):
        r, g, b = (min(v, 255) for v in codes[i + 2:i + 5])
        return f"#{r:02x}{g:02x}{b:02x}", i + 4
    return None, len(codes)  # malformed: ignore the rest of the sequence


def _xterm_256(n: int) -> str:
    n = min(n, 255)
    if n < 8:
        return BASIC_COLORS[n]
    if n < 16:
        return BRIGHT_COLORS[n - 8]
    if n < 232:
        n -= 16
        levels = (0, 95, 135, 175, 215, 255)
        r, g, b = levels[n // 36], levels[n // 6 % 6], levels[n % 6]
    else:
        r = g = b = 8 + (n - 232) * 10
    return f"#{r:02x}{g:02x}{b:02x}"


def parse_lines(lines) -> list[LogEntry]:
    entries = []
    header: tuple[int, str, str, str] | None = None  # (line_no, timestamp, logger, level) being collected
    message_lines: list[str] = []

    def flush():
        while len(message_lines) > 1 and not strip_ansi(message_lines[-1]).strip():
            message_lines.pop()
        entries.append(LogEntry(*header, "\n".join(message_lines)))

    for line_no, line in enumerate(lines, 1):
        line = line.rstrip("\r\n")
        match = LINE_RE.match(line)
        if match:
            if header is not None:
                flush()
            header = (line_no, match["timestamp"], match["logger"], match["level"].upper())
            message_lines = [match["message"]]
        elif header is not None:
            message_lines.append(line)
        elif line.strip():
            # Text before the first recognisable entry gets an entry of its own per line.
            entries.append(LogEntry(line_no, "", "", "", line))
    if header is not None:
        flush()
    return entries


def load_file(path: str) -> list[LogEntry]:
    # utf-8-sig drops the byte order mark that some Windows tools write at the start of the file.
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        return parse_lines(f.read().split("\n"))
