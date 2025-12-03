from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import List
from uuid import uuid4
import time
import os

import requests

from core.copy_engine import CopyEngine
from core.logging_utils import setup_logging
from core.models import FileResult, Job, JobStatus, Link, LinkSettings, IntegrityMode
from .config import load_config
from .job_logger import JobLogger

# адрес сервера (пока жёстко, потом можно вынести в конфиг)
SERVER_URL = "http://127.0.0.1:8000"

# API-key для авторизации агента на сервере (если не задан, работает без него)
API_KEY = os.getenv("BACKUP_AGENT_API_KEY")
DEFAULT_HEADERS = {"X-API-Key": API_KEY} if API_KEY else {}

# как часто опрашивать сервер, если нет задач (в секундах)
POLL_INTERVAL_SECONDS = 10


def send_heartbeat(host) -> None:
    """Отправляем на сервер, что агент жив."""
    payload = {
        "host_id": host.id,
        "name": host.name,
        "os": host.os,
        "agent_version": host.agent_version,
    }
    try:
        resp = requests.post(
            f"{SERVER_URL}/api/v1/hosts/heartbeat",
            json=payload,
            timeout=5,
            headers=DEFAULT_HEADERS,
        )
        resp.raise_for_status()
        print("[AGENT] Heartbeat OK")
    except Exception as exc:
        print(f"[AGENT] Heartbeat failed: {exc}")


def get_next_job_order(host_id: str) -> dict | None:
    """Спрашиваем у сервера, есть ли задание для этого хоста."""
    try:
        resp = requests.get(
            f"{SERVER_URL}/api/v1/jobs/next",
            params={"host_id": host_id},
            timeout=5,
            headers=DEFAULT_HEADERS,
        )
        resp.raise_for_status()
        data = resp.json()
        if data is None:
            print("[AGENT] No job order from server")
            return None
        print(f"[AGENT] Got job order from server: {data}")
        return data
    except Exception as exc:
        print(f"[AGENT] get_next_job_order failed: {exc}")
        return None


def send_file_results(job_id: str, results: List[FileResult]) -> None:
    """Отправляем батч результатов по файлам на сервер."""
    if not results:
        return

    payload = []
    for r in results:
        payload.append(
            {
                "job_id": r.job_id,
                "link_id": r.link_id,
                "src": str(r.src),
                "dst": str(r.dst),
                "status": r.status.value,
                "size_bytes": r.size_bytes,
                "mtime_src": r.mtime_src.isoformat() if r.mtime_src else None,
                "mtime_dst": r.mtime_dst.isoformat() if r.mtime_dst else None,
                "message": r.message,
                "created_at": r.created_at.isoformat(),
            }
        )

    try:
        resp = requests.post(
            f"{SERVER_URL}/api/v1/jobs/{job_id}/file-results",
            json=payload,
            timeout=10,
            headers=DEFAULT_HEADERS,
        )
        resp.raise_for_status()
        data = resp.json()
        print(f"[AGENT] Sent {len(results)} file results, server replied: {data}")
    except Exception as exc:
        print(f"[AGENT] send_file_results failed: {exc}")


def send_job_summary(job: Job) -> None:
    """Отправляем итоговую информацию по задаче на сервер."""
    payload = {
        "job_id": job.id,
        "host_id": job.host_id,
        "status": job.status.value,
        "total_files": job.total_files,
        "total_bytes": job.total_bytes,
        "ok_files": job.ok_files,
        "warning_files": job.warning_files,
        "error_files": job.error_files,
        "created_at": job.created_at.isoformat(),
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "error_message": job.error_message,
    }

    try:
        resp = requests.post(
            f"{SERVER_URL}/api/v1/jobs/{job.id}/summary",
            json=payload,
            timeout=5,
            headers=DEFAULT_HEADERS,
        )
        resp.raise_for_status()
        data = resp.json()
        print(f"[AGENT] Sent job summary, server replied: {data}")
    except Exception as exc:
        print(f"[AGENT] send_job_summary failed: {exc}")


def fetch_links_from_server(host_id: str) -> List[Link]:
    """
    Забираем список links для данного хоста с сервера
    и конвертируем их в объекты core.models.Link.
    """
    try:
        resp = requests.get(
            f"{SERVER_URL}/api/v1/hosts/{host_id}/links",
            timeout=5,
            headers=DEFAULT_HEADERS,
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        print(f"[AGENT] fetch_links_from_server failed: {exc}")
        return []

    links: List[Link] = []

    for item in data:
        try:
            settings = LinkSettings(
                run_mode=item.get("run_mode", "run"),
                overwrite=item.get("overwrite", False),
                verify_size=item.get("verify_size", True),
                verify_mtime=item.get("verify_mtime", True),
                integrity_mode=IntegrityMode(item.get("integrity_mode", "none")),
                min_files_expected=item.get("min_files_expected"),
                max_files_expected=item.get("max_files_expected"),
                min_total_bytes=item.get("min_total_bytes"),
                max_total_bytes=item.get("max_total_bytes"),
                max_file_age_days=item.get("max_file_age_days"),
                options={},
            )
            link = Link(
                id=item["id"],
                name=item.get("name", item["id"]),
                src=Path(item["src"]),
                dst=Path(item["dst"]),
                settings=settings,
                enabled=item.get("enabled", True),
            )
            links.append(link)
        except Exception as exc:
            print(f"[AGENT] failed to parse link item {item}: {exc}")

    return links


def process_one_job(host, links: List[Link], job_logger: JobLogger) -> bool:
    """
    Забираем одно задание с сервера и выполняем его.
    Возвращаем True, если задание было и мы его выполнили,
    False — если заданий нет.
    """
    order = get_next_job_order(host.id)
    if order is None:
        return False

    job_id = order.get("job_id") or f"job-{uuid4()}"

    job = Job(
        id=job_id,
        host_id=host.id,
        profile_id=None,
        link_ids=[link.id for link in links],
        status=JobStatus.PENDING,
        created_at=datetime.now(timezone.utc),
    )

    # Предварительная оценка объёма работы (чтобы на дашборде был честный total_files/total_bytes)
    try:
        estimate_engine = CopyEngine()
        planned_files, planned_bytes = estimate_engine.estimate_job(links)
        job.total_files = planned_files
        job.total_bytes = planned_bytes
        print(
            f"[AGENT] Estimated job {job.id}: files={planned_files}, bytes={planned_bytes}"
        )
    except Exception as exc:
        print(f"[AGENT] estimate_job failed: {exc}")

    # Отправляем на сервер предварительный summary с total_files/total_bytes
    send_job_summary(job)

    results_batch: List[FileResult] = []
    BATCH_SIZE = 100

    def on_progress(res: FileResult):
        print(f"[{res.status}] {res.src} -> {res.dst} ({res.size_bytes} bytes)")
        job_logger.log_file_result(res)

        results_batch.append(res)
        if len(results_batch) >= BATCH_SIZE:
            send_file_results(job.id, results_batch.copy())
            results_batch.clear()

    engine = CopyEngine(progress_cb=on_progress)
    job_result = engine.run_job(job, links)

    # Отправляем оставшиеся результаты
    if results_batch:
        send_file_results(job_result.id, results_batch)
        results_batch.clear()

    # Пишем summary в NDJSON
    job_logger.log_job_summary(job_result)

    # Отправляем финальный summary на сервер
    send_job_summary(job_result)

    print("\n--- JOB SUMMARY (from agent) ---")
    print("job id:", job_result.id)
    print("status:", job_result.status)
    print("files:", job_result.total_files)
    print("ok:", job_result.ok_files)
    print("warn:", job_result.warning_files)
    print("err:", job_result.error_files)
    print("bytes:", job_result.total_bytes)
    print("")

    return True


def main() -> None:
    # Логи агента
    setup_logging("INFO")

    # Конфиг (host + локальные links из agent_config.json, но links мы сейчас не используем)
    config_path = Path("agent_config.json")
    host, _links_from_file = load_config(config_path)

    print(f"Loaded config for host: {host.name} (id={host.id}, os={host.os})")
    print(f"[AGENT] SERVER_URL={SERVER_URL}")
    print(f"[AGENT] API_KEY is {'set' if API_KEY else 'NOT set'}")

    job_logger = JobLogger(base_dir=Path("logs"))

    print("[AGENT] Starting main loop. Press Ctrl+C to stop.")

    try:
        while True:
            # 1) Шлём heartbeat
            send_heartbeat(host)

            # 2) Забираем актуальные links с сервера для этого хоста
            links = fetch_links_from_server(host.id)
            if not links:
                print("[AGENT] No links from server for this host, nothing to do.")
            else:
                print(f"[AGENT] Got {len(links)} links from server")

                # 3) Пытаемся взять и выполнить одно задание
                got_job = process_one_job(host, links, job_logger)

                if not got_job:
                    print("[AGENT] No job from server right now")

            # 4) Пауза и повторяем цикл
            print(f"[AGENT] Sleeping {POLL_INTERVAL_SECONDS} seconds...")
            time.sleep(POLL_INTERVAL_SECONDS)

    except KeyboardInterrupt:
        print("\n[AGENT] Stopped by user (Ctrl+C)")


if __name__ == "__main__":
    main()
