import logging
import sys


def setup_logging(level: str = "INFO") -> None:
    """
    Простая настройка логов.
    Можно вызывать и на сервере, и на агенте.
    """
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[logging.StreamHandler(sys.stdout)],
    )
