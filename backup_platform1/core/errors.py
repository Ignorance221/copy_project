class BackupError(Exception):
    """Базовая ошибка для всей системы бэкапов."""


class CopyFailedError(BackupError):
    """Ошибка при копировании конкретного файла."""

    def __init__(self, src: str, dst: str, reason: str) -> None:
        super().__init__(f"Failed to copy {src} -> {dst}: {reason}")
        self.src = src
        self.dst = dst
        self.reason = reason


class JobAbortedError(BackupError):
    """Задача была прервана (например, по запросу пользователя)."""
