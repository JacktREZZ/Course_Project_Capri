import logging


class _SkipHealthChecks(logging.Filter):
    """The control panel polls /health every couple of seconds; keep that out of the access log."""

    def filter(self, record: logging.LogRecord) -> bool:
        return "/health" not in record.getMessage()


def configure_logging() -> None:
    """Make the application's own log lines (capri.*, telegram_notifier) visible next to uvicorn's."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    for noisy in ("httpx", "httpcore"):  # one INFO line per HTTP call is just noise
        logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").addFilter(_SkipHealthChecks())
