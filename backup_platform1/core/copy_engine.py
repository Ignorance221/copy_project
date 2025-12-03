from __future__ import annotations

import logging
import shutil
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Optional, List

from .errors import CopyFailedError, JobAbortedError
from .models import (
    FileResult,
    FileStatus,
    IntegrityMode,
    Job,
    JobStatus,
    Link,
)

logger = logging.getLogger(__name__)

# --- НАСТРОЙКА БЕЗОПАСНОСТИ ДЛЯ DST ---

# Список разрешённых корневых папок, в которые можно писать.
# По умолчанию пусто => ограничение выключено (как у тебя сейчас).
# В проде на Linux, например:
# ALLOWED_DST_ROOTS = [Path("/mnt/nas_backups"), Path("/backup")]
#
# В проде на Windows, например:
# ALLOWED_DST_ROOTS = [Path(r"Z:\backups")]
ALLOWED_DST_ROOTS: List[Path] = []  # пока пусто, для dev

# Тип колбэка для прогресса
ProgressCallback = Callable[[FileResult], None]


class CopyEngine:
    """
    Чистый движок копирования.
    Используется агентом, тестами, при желании можно дергать и с сервера.
    """

    def __init__(self, progress_cb: Optional[ProgressCallback] = None) -> None:
        self._progress_cb = progress_cb
        self._abort_flag = False

    # --- Публичный метод ---

    def request_abort(self) -> None:
        logger.warning("Abort requested")
        self._abort_flag = True

    def estimate_job(self, links: Iterable[Link]) -> tuple[int, int]:
        """
        Быстрый предварительный расчёт: сколько файлов и байт нужно скопировать
        по заданным Link. Ничего не копирует, просто обходит исходные каталоги
        и учитывает проверки безопасности назначения (разрешённые корни и симлинки).
        """
        total_files = 0
        total_bytes = 0

        for link in links:
            if not link.enabled:
                continue

            src_root = link.src
            dst_root = link.dst

            if not src_root.exists():
                logger.warning(
                    "Source path %s does not exist, skipping link in estimate",
                    src_root,
                )
                continue

            # Проверяем корень назначения так же, как при реальном копировании
            if not self._is_dst_under_allowed_root(dst_root):
                logger.warning(
                    "Destination root %s is not allowed in estimate for link %s",
                    dst_root,
                    link.id,
                )
                continue

            # Обходим исходный каталог рекурсивно
            try:
                for src_path in src_root.rglob("*"):
                    if not src_path.is_file():
                        continue

                    # На всякий случай игнорируем симлинки-источники
                    if src_path.is_symlink():
                        continue

                    rel = src_path.relative_to(src_root)
                    dst_path = dst_root / rel

                    # Проверяем путь назначения на симлинки и допустимые корни
                    if self._dst_has_symlink_in_path(dst_path):
                        continue
                    if not self._is_dst_under_allowed_root(dst_path):
                        continue

                    try:
                        size = src_path.stat().st_size
                    except OSError:
                        continue

                    total_files += 1
                    total_bytes += size
            except OSError as exc:
                logger.warning(
                    "Failed to walk source path %s during estimate: %s",
                    src_root,
                    exc,
                )
                continue

        return total_files, total_bytes


    def run_job(self, job: Job, links: Iterable[Link]) -> Job:
        """
        Запустить задачу: пройти по всем Link и скопировать файлы.
        Возвращает обновлённый Job.
        """

        logger.info("Starting job %s on host %s", job.id, job.host_id)
        job = replace(job)
        job.status = JobStatus.RUNNING
        job.started_at = datetime.now(timezone.utc)

        total_files = 0
        total_bytes = 0
        ok_files = 0
        warn_files = 0
        err_files = 0

        # сюда будем складывать текстовые предупреждения по link'ам
        job_warnings: List[str] = []

        try:
            for link in links:
                if not link.enabled:
                    logger.info("Link %s is disabled, skipping", link.id)
                    continue

                self._check_abort()

                logger.info(
                    "Processing link %s (%s): %s -> %s",
                    link.id,
                    link.name,
                    link.src,
                    link.dst,
                )

                link_results = self._run_link(job, link)

                # агрегируем статистику по link в job
                for res in link_results:
                    total_files += 1
                    total_bytes += res.size_bytes
                    if res.status == FileStatus.OK:
                        ok_files += 1
                    elif res.status == FileStatus.ERROR:
                        err_files += 1
                    elif res.status in (FileStatus.CHANGED, FileStatus.SKIPPED):
                        warn_files += 1

                # отдельно — проверка ожиданий по количеству/объёму/возрасту
                self._check_link_expectations(link, link_results, job_warnings)

            # заполняем сводку по задаче
            job.total_files = total_files
            job.total_bytes = total_bytes
            job.ok_files = ok_files
            job.error_files = err_files
            job.warning_files = warn_files

            # формируем итоговый статус
            if err_files > 0:
                job.status = JobStatus.FAILED
            elif warn_files > 0 or job_warnings:
                job.status = JobStatus.WARNING
            else:
                job.status = JobStatus.SUCCESS

            # если есть текстовые предупреждения по link'ам — добавим в error_message,
            # но не перезатрём уже существующее сообщение об ошибке
            if job_warnings and not job.error_message:
                job.error_message = " ; ".join(job_warnings)

            logger.info(
                "Job %s finished: status=%s, files=%d, ok=%d, warn=%d, err=%d",
                job.id,
                job.status,
                total_files,
                ok_files,
                warn_files,
                err_files,
            )

        except JobAbortedError as exc:
            logger.warning("Job %s aborted: %s", job.id, exc)
            job.status = JobStatus.CANCELED
            job.error_message = str(exc)

        except Exception as exc:
            logger.exception("Unexpected error while running job %s", job.id)
            job.status = JobStatus.FAILED
            job.error_message = str(exc)

        finally:
            job.finished_at = datetime.now(timezone.utc)

        return job

    # --- Внутренние помощники ---

    def _check_abort(self) -> None:
        if self._abort_flag:
            raise JobAbortedError("Job aborted by request")

    def _report_progress(self, result: FileResult) -> None:
        logger.debug(
            "File result: %s -> %s (%s, %d bytes)",
            result.src,
            result.dst,
            result.status,
            result.size_bytes,
        )
        if self._progress_cb is not None:
            self._progress_cb(result)

    # --- Проверки безопасного пути назначения ---

    def _is_dst_under_allowed_root(self, dst: Path) -> bool:
        """
        Проверяем, что конечный путь dst лежит под одним из разрешённых корней.
        Если ALLOWED_DST_ROOTS пустой — считаем, что всё разрешено.
        """
        if not ALLOWED_DST_ROOTS:
            return True

        try:
            resolved = dst.resolve()
        except OSError:
            # если не можем резолвнуть — лучше не писать
            return False

        for root in ALLOWED_DST_ROOTS:
            try:
                resolved.relative_to(root.resolve())
                return True
            except ValueError:
                continue
        return False

    def _dst_has_symlink_in_path(self, dst: Path) -> bool:
        """
        Проверяем, есть ли по пути dst (или его родителям) симлинки.
        Если есть — считаем путь небезопасным.
        """
        try:
            for p in [dst] + list(dst.parents):
                if p.exists() and p.is_symlink():
                    return True
        except OSError:
            # Если что-то странное с файловой системой — лучше перестраховаться
            return True
        return False

    # --- Проверка ожиданий по LinkSettings (min/max/age) ---

    def _check_link_expectations(
        self,
        link: Link,
        results: List[FileResult],
        warnings: List[str],
    ) -> None:
        """
        Проверяем min_files_expected / max_files_expected / min_total_bytes /
        max_total_bytes / max_file_age_days для одного link'а.
        Если что-то подозрительное — добавляем текст в warnings.
        """
        s = link.settings
        if not results:
            # если совсем нет файлов, имеет смысл реагировать только на min_files_expected,
            # но решение оставляем на усмотрение админа — по дефолту ничего не пишем
            if s.min_files_expected:
                msg = (
                    f"[{link.name}] ожидалось не меньше {s.min_files_expected} файлов, "
                    f"но скопировано 0"
                )
                warnings.append(msg)
            return

        total_files = len(results)
        total_bytes = sum(r.size_bytes for r in results)

        # для возраста смотрим на самый "свежий" исходный файл
        # (если даже он старый, значит всё старое)
        mtime_src_values = [r.mtime_src for r in results if r.mtime_src is not None]
        last_mtime_src = max(mtime_src_values) if mtime_src_values else None
        now = datetime.now(timezone.utc)

        # --- по количеству файлов ---
        if s.min_files_expected is not None and total_files < s.min_files_expected:
            warnings.append(
                f"[{link.name}] файлов меньше ожидаемого: {total_files} < {s.min_files_expected}"
            )

        if s.max_files_expected is not None and total_files > s.max_files_expected:
            warnings.append(
                f"[{link.name}] файлов больше ожидаемого: {total_files} > {s.max_files_expected}"
            )

        # --- по общему объёму ---
        if s.min_total_bytes is not None and total_bytes < s.min_total_bytes:
            warnings.append(
                f"[{link.name}] объём меньше ожидаемого: {total_bytes} < {s.min_total_bytes} байт"
            )

        if s.max_total_bytes is not None and total_bytes > s.max_total_bytes:
            warnings.append(
                f"[{link.name}] объём больше ожидаемого: {total_bytes} > {s.max_total_bytes} байт"
            )

        # --- по возрасту файлов ---
        if s.max_file_age_days is not None and last_mtime_src is not None:
            age_days = (now - last_mtime_src).days
            if age_days > s.max_file_age_days:
                warnings.append(
                    f"[{link.name}] самые свежие файлы старше {s.max_file_age_days} дней "
                    f"(≈ {age_days} дней)"
                )

    # --- Обработка одной связи ---

    def _run_link(self, job: Job, link: Link) -> list[FileResult]:
        results: list[FileResult] = []

        src_root = link.src
        dst_root = link.dst

        if not src_root.exists():
            logger.warning("Source path %s does not exist, skipping link", src_root)
            return results

        # Проверяем корень назначения
        if not self._is_dst_under_allowed_root(dst_root):
            logger.error(
                "Destination root %s is not under allowed roots, skipping link %s",
                dst_root,
                link.id,
            )
            # Можно вернуть один FileResult с ошибкой, но сейчас просто скипнем всю связь
            return results

        for src_path in src_root.rglob("*"):
            self._check_abort()

            # Пропускаем директории
            if src_path.is_dir():
                continue

            # Пропускаем симлинки в источнике
            try:
                if src_path.is_symlink():
                    logger.info("Skipping symlink in src: %s", src_path)
                    continue
            except OSError:
                logger.warning("Cannot stat (maybe broken symlink) %s, skipping", src_path)
                continue

            rel = src_path.relative_to(src_root)
            dst_path = dst_root / rel

            # Проверяем путь назначения на симлинки и разрешённые корни
            if self._dst_has_symlink_in_path(dst_path):
                logger.warning("Skipping dst with symlink in path: %s", dst_path)
                continue

            if not self._is_dst_under_allowed_root(dst_path):
                logger.warning("Skipping dst outside allowed roots: %s", dst_path)
                continue

            # Убеждаемся, что директория назначения существует
            dst_path.parent.mkdir(parents=True, exist_ok=True)

            try:
                file_result = self._copy_one_file(job, link, src_path, dst_path)
            except CopyFailedError as exc:
                logger.error(str(exc))
                file_result = FileResult(
                    job_id=job.id,
                    link_id=link.id,
                    src=src_path,
                    dst=dst_path,
                    status=FileStatus.ERROR,
                    size_bytes=0,
                    message=exc.reason,
                )

            results.append(file_result)
            self._report_progress(file_result)

        return results

    # --- Копирование одного файла ---

    def _copy_one_file(self, job: Job, link: Link, src: Path, dst: Path) -> FileResult:
        """
        Копирование одного файла с учётом настроек LinkSettings.

        Сейчас делаем:
          - учитываем overwrite;
          - копируем через временный файл *.part;
          - копируем метаданные (shutil.copy2 на временный файл);
          - проверяем размер (verify_size);
          - помечаем подозрительную разницу по mtime (verify_mtime);
          - IntegrityMode пока только логируем.
        """
        settings = link.settings

        # Стата источника
        try:
            src_stat = src.stat()
        except OSError as exc:
            raise CopyFailedError(str(src), str(dst), f"stat failed: {exc}") from exc

        size = src_stat.st_size
        src_mtime = datetime.fromtimestamp(src_stat.st_mtime, tz=timezone.utc)

        # Если dst уже есть и overwrite выключен
        if dst.exists() and not settings.overwrite:
            try:
                dst_mtime = datetime.fromtimestamp(dst.stat().st_mtime, tz=timezone.utc)
            except OSError:
                dst_mtime = None

            return FileResult(
                job_id=job.id,
                link_id=link.id,
                src=src,
                dst=dst,
                status=FileStatus.SKIPPED,
                size_bytes=size,
                mtime_src=src_mtime,
                mtime_dst=dst_mtime,
                message="Destination exists, overwrite disabled",
            )

        # Копируем через временный файл *.part
        tmp_dst = dst.with_suffix(dst.suffix + ".part")

        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, tmp_dst)
            # атомарная подмена временного файла на конечный
            tmp_dst.replace(dst)
        except OSError as exc:
            try:
                if tmp_dst.exists():
                    tmp_dst.unlink()
            except OSError:
                pass
            raise CopyFailedError(str(src), str(dst), f"copy failed: {exc}") from exc

        # Стата назначения
        try:
            dst_stat = dst.stat()
        except OSError as exc:
            raise CopyFailedError(str(src), str(dst), f"dst stat failed: {exc}") from exc

        dst_size = dst_stat.st_size
        dst_mtime = datetime.fromtimestamp(dst_stat.st_mtime, tz=timezone.utc)

        status = FileStatus.OK
        message: Optional[str] = None

        # --- Проверка размера ---
        if settings.verify_size and dst_size != size:
            status = FileStatus.ERROR
            message = f"Size mismatch: src={size}, dst={dst_size}"

        # --- Проверка mtime ---
        if settings.verify_mtime and dst_mtime < src_mtime and status == FileStatus.OK:
            status = FileStatus.CHANGED
            message = "Destination mtime is older than source"

        # --- Целостность (hash'и пока не считаем, только логируем) ---
        if settings.integrity_mode != IntegrityMode.NONE and status == FileStatus.OK:
            logger.debug(
                "IntegrityMode %s requested, but hash checks are not implemented yet",
                settings.integrity_mode,
            )

        return FileResult(
            job_id=job.id,
            link_id=link.id,
            src=src,
            dst=dst,
            status=status,
            size_bytes=size,
            mtime_src=src_mtime,
            mtime_dst=dst_mtime,
            message=message,
        )


def copy_file(src: Path, dst: Path) -> None:
    """
    Простая обёртка над shutil.copy2 для единичных сценариев.
    """
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    except OSError as exc:
        raise CopyFailedError(str(src), str(dst), f"copy failed: {exc}") from exc
