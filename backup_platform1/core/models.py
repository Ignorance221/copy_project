from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional


# ---------- Базовые типы ----------

class JobStatus(str, Enum):
    PENDING = "pending"      # задача создана, но ещё не запущена
    RUNNING = "running"      # выполняется
    SUCCESS = "success"      # завершена успешно
    WARNING = "warning"      # завершена, но есть предупреждения
    FAILED = "failed"        # упала с ошибкой
    CANCELED = "canceled"    # вручную отменена


class FileStatus(str, Enum):
    OK = "ok"
    SKIPPED = "skipped"
    CHANGED = "changed"
    ERROR = "error"


class IntegrityMode(str, Enum):
    NONE = "none"
    QUICK = "quick"
    THOROUGH = "thorough"
    FULL = "full"


# ---------- Настройки связи (почти как в твоём приложении) ----------

@dataclass
class LinkSettings:
    # Как формировать папку по дате: run/newest/oldest и т.п.
    run_mode: str = "run"

    overwrite: bool = False
    verify_size: bool = True
    verify_mtime: bool = True

    integrity_mode: IntegrityMode = IntegrityMode.NONE

    # Проверки на аномалии
    min_files_expected: Optional[int] = None
    max_files_expected: Optional[int] = None
    min_total_bytes: Optional[int] = None
    max_total_bytes: Optional[int] = None

    # Макс "возраст" файлов в днях
    max_file_age_days: Optional[int] = None

    # Дополнительные опции для будущего
    options: Dict[str, str] = field(default_factory=dict)


@dataclass
class Link:
    """
    Одна "связь" для копирования: из src в dst с настройками.
    src/dst – обычные пути для агента (для сервера это просто текст).
    """
    id: str
    name: str
    src: Path
    dst: Path
    settings: LinkSettings = field(default_factory=LinkSettings)
    enabled: bool = True


@dataclass
class Profile:
    """
    Набор связей, который логически объединён (например "Бэкап 1С", "Бэкап фото").
    """
    id: str
    name: str
    links: List[Link] = field(default_factory=list)
    enabled: bool = True


# ---------- Сущности для распределённой системы ----------

@dataclass
class Host:
    """
    Хост/агент, на котором стоит наша программа.
    """
    id: str          # внутренний ID в системе
    name: str        # человекочитаемое имя ("fileserver-1", "win-sql-01")
    os: str          # "linux", "windows", "astra-linux" и т.п.
    agent_version: Optional[str] = None
    last_seen: Optional[datetime] = None
    enabled: bool = True


@dataclass
class Job:
    """
    Задание на запуск копирования.
    В будущем сервер будет создавать Job, а агент забирать и выполнять.
    """
    id: str
    host_id: str         # на каком хосте выполняется
    profile_id: Optional[str] = None
    link_ids: List[str] = field(default_factory=list)

    status: JobStatus = JobStatus.PENDING
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None

    # Поля для простого резюме результатов
    total_files: int = 0
    total_bytes: int = 0
    ok_files: int = 0
    error_files: int = 0
    warning_files: int = 0

    error_message: Optional[str] = None


@dataclass
class FileResult:
    """
    Результат по одному файлу при выполнении Job.
    Это то, что сейчас у тебя по сути лежит в NDJSON-логах.
    """
    job_id: str
    link_id: str
    src: Path
    dst: Path

    status: FileStatus
    size_bytes: int
    mtime_src: Optional[datetime] = None
    mtime_dst: Optional[datetime] = None

    message: Optional[str] = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
