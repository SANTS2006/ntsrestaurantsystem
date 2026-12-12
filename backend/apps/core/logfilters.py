"""Logging filter that keeps the platform administration's secret address out of log lines (no Django imports: loaded while logging is configured)."""
import logging
import re

_IN_PATH = re.compile(r"/[A-Za-z0-9]{32}(?=/|\b)")


class RedactSecrets(logging.Filter):
    """Replaces any 32-character path segment in a log line with /[secret]."""

    def filter(self, record):
        try:
            record.msg = _IN_PATH.sub("/[secret]", str(record.msg))
            if isinstance(record.args, tuple):  # (a mapping used for %(name)s formatting is left alone)
                record.args = tuple(_IN_PATH.sub("/[secret]", a) if isinstance(a, str) else a for a in record.args)
        except Exception:  # noqa: BLE001 - never break logging
            pass
        return True
