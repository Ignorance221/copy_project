from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Iterable

from core.models import FileResult, Job


class JobLogger:
    """
    Пишет результаты задач в NDJSON-файлы.
    Один файл на день: logs/YYYY-MM-DD.ndjson
    """

    def __init__(self, base_dir: Path | None = None) -> None:
        if base_dir is None:
            base_dir = Path("logs")
        self.base_dir = base_dir
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _get_log_path(self, dt: datetime) -> Path:
        date_str = dt.date().isoformat()  # YYYY-MM-DD
        return self.base_dir / f"{date_str}.ndjson"

    def log_file_result(self, result: FileResult) -> None:
        """
        Пишем одну строку про файл.
        """
        log_path = self._get_log_path(result.created_at)
        payload = {
            "type": "file",
            **self._serialize(result),
        }
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")

    def log_job_summary(self, job: Job) -> None:
        """
        Пишем итоговую строку про всю задачу.
        """
        dt = job.finished_at or job.created_at
        log_path = self._get_log_path(dt)
        payload = {
            "type": "job_summary",
            **self._serialize(job),
        }
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")

    # ----- Вспомогательное -----

    def _serialize(self, obj) -> dict:
        """
        Превращаем dataclass в JSON-дружественный словарь.
        Преобразуем datetime и Path.
        """
        raw = asdict(obj)
        return self._convert_values(raw)

    def _convert_values(self, value):
        if isinstance(value, datetime):
            return value.isoformat()
        if isinstance(value, Path):
            return str(value)
        if isinstance(value, dict):
            return {k: self._convert_values(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._convert_values(v) for v in value]
        return value
