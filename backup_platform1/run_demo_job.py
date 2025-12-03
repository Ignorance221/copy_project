from pathlib import Path

from core.logging_utils import setup_logging
from core.models import Job, Link, LinkSettings
from core.copy_engine import CopyEngine


def main() -> None:
    # Включаем подробные логи в консоль
    setup_logging("DEBUG")

    # Папки для теста: ПОМЕНЯЙ ПОД СЕБЯ, если нужно
    src = Path(r"D:\backup_platform_p\demo_src")
    dst = Path(r"D:\backup_platform_p\demo_dst")

    print(f"Source:      {src}")
    print(f"Destination: {dst}")

    if not src.exists():
        print("Папка источника не найдена, создай её и положи туда файлы:", src)
        return

    # Папку назначения создаём, если её нет
    dst.mkdir(parents=True, exist_ok=True)

    # Минимальные настройки связи
    settings = LinkSettings(
        overwrite=True,   # для демо проще разрешить перезапись
    )

    link = Link(
        id="link-1",
        name="Test link",
        src=src,
        dst=dst,
        settings=settings,
        enabled=True,
    )

    job = Job(
        id="job-1",
        host_id="host-1",
        # profile_id и created_at, status и т.п. возьмутся из дефолтов
        link_ids=[link.id],
    )

    # Колбэк прогресса: просто печатаем инфу по файлам
    def on_progress(res):
        print(f"[{res.status}] {res.src} -> {res.dst} ({res.size_bytes} bytes)")

    engine = CopyEngine(progress_cb=on_progress)
    job_result = engine.run_job(job, [link])

    print("\n--- JOB SUMMARY ---")
    print("status:", job_result.status)
    print("files:", job_result.total_files)
    print("ok:", job_result.ok_files)
    print("warn:", job_result.warning_files)
    print("err:", job_result.error_files)
    print("bytes:", job_result.total_bytes)


if __name__ == "__main__":
    main()
