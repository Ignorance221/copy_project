from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional
from uuid import uuid4
import os
import secrets

from fastapi import FastAPI, Request, HTTPException, Depends, Header
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from sqlalchemy import func
from sqlalchemy.orm import Session

from core.logging_utils import setup_logging
from .schemas import (
    FileResultIn,
    HostHeartbeat,
    JobOrder,
    JobSummaryIn,
    LinkOut,
)
from .db import get_db, engine
from .models_db import Base, HostDB, JobDB, FileResultDB, LinkDB

# --- Инициализация ---

app = FastAPI(title="Backup Platform Server")

setup_logging("INFO")

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

security = HTTPBasic()

ADMIN_USERNAME = os.getenv("BACKUP_ADMIN_USER", "admin")
ADMIN_PASSWORD = os.getenv("BACKUP_ADMIN_PASSWORD", "admin")
AGENT_API_KEY = os.getenv("BACKUP_AGENT_API_KEY")


def get_current_username(credentials: HTTPBasicCredentials = Depends(security)) -> str:
    """Простая HTTP Basic-аутентификация для веб-интерфейса."""
    correct_username = secrets.compare_digest(credentials.username, ADMIN_USERNAME)
    correct_password = secrets.compare_digest(credentials.password, ADMIN_PASSWORD)
    if not (correct_username and correct_password):
        raise HTTPException(
            status_code=401,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


def verify_agent_api_key(x_api_key: Optional[str] = Header(None, alias="X-API-Key")) -> None:
    """Проверяем API-key для запросов от агентов."""
    if not AGENT_API_KEY:
        # если ключ не задан, проверку отключаем (dev-режим)
        return
    if x_api_key != AGENT_API_KEY:
        raise HTTPException(status_code=401, detail="Invalid or missing API key")


# Очередь заданий в памяти (только на время выполнения процесса)
JOB_QUEUE: List[JobOrder] = []


# --- События приложения ---

@app.on_event("startup")
def on_startup():
    # создаём таблицы, если их ещё нет
    Base.metadata.create_all(bind=engine)


# --- Вспомогательные функции ---

def _create_job_order_for_host(host_id: str, db: Session) -> JobOrder:
    """
    Создаём запись Job в БД и JobOrder в очереди.
    """
    now = datetime.now(timezone.utc)
    job_id = f"job-{uuid4()}"

    job = JobDB(
        id=job_id,
        host_id=host_id,
        status="pending",
        total_files=0,
        total_bytes=0,
        ok_files=0,
        warning_files=0,
        error_files=0,
        created_at=now,
        started_at=None,
        finished_at=None,
        error_message=None,
    )
    db.add(job)
    db.commit()

    order = JobOrder(job_id=job_id, host_id=host_id, mode="run_all_local_links")
    JOB_QUEUE.append(order)
    print(f"[SERVER] created job {job_id} for host {host_id}")
    return order


def _maybe_schedule_for_host(host_id: str, db: Session) -> None:
    """
    Проверяем, не пора ли создать задачу по расписанию для данного хоста.
    Простая логика:
      - берём все links этого хоста, у которых enabled=True и задано расписание;
      - если сейчас совпадает и день недели/месяца, и время,
        и мы ещё не создавали задачу в эту минуту (schedule_last_run_at),
        и нет уже pending/running job для этого хоста —
        создаём Job и обновляем schedule_last_run_at.
    """
    from datetime import datetime

    now = datetime.now()
    now_minute = now.replace(second=0, microsecond=0)

    # Если уже есть незавершённая задача — не плодим новые
    active_job = (
        db.query(JobDB)
        .filter(JobDB.host_id == host_id)
        .filter(JobDB.status.in_(["pending", "running"]))
        .first()
    )
    if active_job is not None:
        return

    links = (
        db.query(LinkDB)
        .filter(LinkDB.host_id == host_id)
        .filter(LinkDB.enabled == True)
        .all()
    )
    if not links:
        return

    def _match_schedule(link) -> bool:
        # Время суток
        if not link.schedule_time:
            return False
        try:
            hh_str, mm_str = link.schedule_time.split(":")
            hh = int(hh_str)
            mm = int(mm_str)
        except Exception:
            return False
        if now.hour != hh or now.minute != mm:
            return False

        # День недели
        if link.schedule_days_of_week:
            if link.schedule_days_of_week.strip() not in ("*", ""):
                allowed = {
                    part.strip().lower()
                    for part in link.schedule_days_of_week.split(",")
                    if part.strip()
                }
                weekday_idx = now.weekday()  # 0=Mon..6=Sun
                names = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
                weekday_name = names[weekday_idx]
                if weekday_name not in allowed:
                    return False

        # День месяца
        if link.schedule_days_of_month:
            if link.schedule_days_of_month.strip() not in ("*", ""):
                try:
                    allowed_days = {
                        int(part)
                        for part in link.schedule_days_of_month.split(",")
                        if part.strip()
                    }
                except Exception:
                    allowed_days = set()
                if allowed_days and now.day not in allowed_days:
                    return False

        return True

    due_links = []
    for ln in links:
        if not _match_schedule(ln):
            continue
        if ln.schedule_last_run_at:
            last_minute = ln.schedule_last_run_at.replace(second=0, microsecond=0)
            if last_minute == now_minute:
                continue
        due_links.append(ln)

    if not due_links:
        return

    # Создаём одну Job на хост и помечаем все сработавшие связи
    _create_job_order_for_host(host_id, db)
    for ln in due_links:
        ln.schedule_last_run_at = now
    db.commit()
    print(f"[SERVER] scheduled job for host {host_id} by {len(due_links)} link(s)")

def _parse_int(value: Optional[str]) -> Optional[int]:
    """
    Простой парсер int из строки формы:
      - пустая строка / None -> None
      - некорректное число -> None
    """
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None


# --- Эндпоинты API ---

@app.get("/")
def root():
    return {"status": "ok", "time": datetime.now(timezone.utc).isoformat()}


@app.post("/api/v1/hosts/heartbeat")
def host_heartbeat(payload: HostHeartbeat, db: Session = Depends(get_db), agent_auth: None = Depends(verify_agent_api_key)):
    """
    Агент сообщает, что жив, и присылает информацию о себе.
    Сохраняем/обновляем запись в БД.
    """
    now = datetime.now(timezone.utc)

    host = db.get(HostDB, payload.host_id)
    if host is None:
        host = HostDB(
            id=payload.host_id,
            name=payload.name,
            os=payload.os,
            agent_version=payload.agent_version,
            last_seen=now,
            enabled=True,
        )
        db.add(host)
    else:
        host.name = payload.name
        host.os = payload.os
        host.agent_version = payload.agent_version
        host.last_seen = now

    db.commit()
    return {"status": "ok"}


@app.post("/api/v1/jobs/orders", response_model=JobOrder)
def create_job_order(host_id: str, db: Session = Depends(get_db)):
    """
    API-эндпоинт, чтобы создать задание для хоста (используется /docs, внешние системы).
    """
    return _create_job_order_for_host(host_id, db)


@app.get("/api/v1/jobs/next", response_model=Optional[JobOrder])
def get_next_job(host_id: str, db: Session = Depends(get_db), agent_auth: None = Depends(verify_agent_api_key)):
    """
    Агент спрашивает: “есть ли для меня задание?”
    Сначала проверяем планировщик для этого хоста,
    затем смотрим очередь JOB_QUEUE.
    """
    _maybe_schedule_for_host(host_id, db)

    for idx, order in enumerate(JOB_QUEUE):
        if order.host_id == host_id:
            return JOB_QUEUE.pop(idx)
    return None



@app.post("/api/v1/jobs/{job_id}/file-results")
def accept_file_results(
    job_id: str,
    results: List[FileResultIn],
    db: Session = Depends(get_db),
):
    """
    Агент присылает результаты по файлам.
    Сохраняем их в таблице file_results.
    """
    job = db.get(JobDB, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")

    count = len(results)

    for r in results:
        row = FileResultDB(
            job_id=job_id,
            link_id=r.link_id,
            src=r.src,
            dst=r.dst,
            status=r.status,
            size_bytes=r.size_bytes,
            mtime_src=r.mtime_src,
            mtime_dst=r.mtime_dst,
            message=r.message,
            created_at=r.created_at,
        )
        db.add(row)

    db.commit()

    if count > 0:
        first = results[0]
        print(
            f"[SERVER] got {count} file results for job {job_id}. "
            f"Example: {first.status} {first.src} -> {first.dst}"
        )
    else:
        print(f"[SERVER] got 0 file results for job {job_id}")

    return {"status": "ok", "received": count}


@app.post("/api/v1/jobs/{job_id}/summary")
def accept_job_summary(
    job_id: str,
    summary: JobSummaryIn,
    db: Session = Depends(get_db),
):
    """
    Итог по задаче: сколько файлов, байт, статус, ошибка и т.п.
    Обновляем запись Job в БД.
    """
    job = db.get(JobDB, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")

    job.status = summary.status
    job.total_files = summary.total_files
    job.total_bytes = summary.total_bytes
    job.ok_files = summary.ok_files
    job.warning_files = summary.warning_files
    job.error_files = summary.error_files

    # started_at обновляем только если пришло значение
    if summary.started_at is not None:
        job.started_at = summary.started_at

    # finished_at заполняем только для завершённых статусов
    terminal_statuses = {"success", "warning", "failed", "canceled"}
    if summary.finished_at is not None:
        job.finished_at = summary.finished_at
    elif summary.status in terminal_statuses:
        job.finished_at = datetime.now(timezone.utc)

    job.error_message = summary.error_message

    db.commit()

    print(
        f"[SERVER] job {job_id} summary: status={summary.status}, "
        f"files={summary.total_files}, bytes={summary.total_bytes}"
    )

    return {"status": "ok"}


@app.get("/api/v1/hosts/{host_id}/links", response_model=List[LinkOut])
def get_links_for_host(host_id: str, db: Session = Depends(get_db), agent_auth: None = Depends(verify_agent_api_key)):
    """
    Отдаём агенту список links для данного хоста.
    """
    links = (
        db.query(LinkDB)
        .filter(LinkDB.host_id == host_id, LinkDB.enabled == True)
        .order_by(LinkDB.id)
        .all()
    )

    result: List[LinkOut] = []
    for ln in links:
        result.append(
            LinkOut(
                id=ln.id,
                host_id=ln.host_id,
                name=ln.name,
                src=ln.src,
                dst=ln.dst,
                enabled=ln.enabled,
                run_mode=ln.run_mode,
                overwrite=ln.overwrite,
                verify_size=ln.verify_size,
                verify_mtime=ln.verify_mtime,
                integrity_mode=ln.integrity_mode,
                min_files_expected=ln.min_files_expected,
                max_files_expected=ln.max_files_expected,
                min_total_bytes=ln.min_total_bytes,
                max_total_bytes=ln.max_total_bytes,
                max_file_age_days=ln.max_file_age_days,
            )
        )
    return result


# --- Веб-интерфейс: хосты/джобы ---


@app.get("/api/v1/jobs/{job_id}/progress")
def get_job_progress(job_id: str, db: Session = Depends(get_db)):
    """Текущий прогресс задачи для дашборда."""
    job = db.get(JobDB, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")

    processed_files = (
        db.query(func.count(FileResultDB.id))
        .filter(FileResultDB.job_id == job_id)
        .scalar()
        or 0
    )

    processed_bytes = (
        db.query(func.coalesce(func.sum(FileResultDB.size_bytes), 0))
        .filter(
            FileResultDB.job_id == job_id,
            FileResultDB.status.in_(["ok", "changed", "warning"]),
        )
        .scalar()
        or 0
    )

    return {
        "job_id": job_id,
        "status": job.status,
        "processed_files": processed_files,
        "processed_bytes": processed_bytes,
        "total_files": job.total_files or 0,
        "total_bytes": job.total_bytes or 0,
    }


@app.get("/ui/hosts", response_class=HTMLResponse)
def ui_hosts(request: Request, db: Session = Depends(get_db), username: str = Depends(get_current_username)):
    """
    Список хостов (агентов), которые присылали heartbeat.
    """
    hosts = db.query(HostDB).order_by(HostDB.id).all()
    return templates.TemplateResponse(
        "hosts.html",
        {
            "request": request,
            "hosts": hosts,
        },
    )



@app.get("/ui/dashboard", response_class=HTMLResponse)
def ui_dashboard(request: Request, db: Session = Depends(get_db), username: str = Depends(get_current_username)):
    """Простой дашборд с активными задачами."""
    active_jobs = (
        db.query(JobDB)
        .filter(JobDB.status.in_(["pending", "running"]))
        .order_by(JobDB.created_at.desc())
        .all()
    )

    return templates.TemplateResponse(
        "dashboard.html",
        {
            "request": request,
            "jobs": active_jobs,
        },
    )


@app.get("/ui/jobs", response_class=HTMLResponse)
def ui_jobs(request: Request, db: Session = Depends(get_db), username: str = Depends(get_current_username)):
    """
    Список задач + форма создания новой задачи для выбранного хоста.
    """
    jobs = db.query(JobDB).order_by(JobDB.created_at.desc()).all()
    hosts = db.query(HostDB).order_by(HostDB.id).all()

    return templates.TemplateResponse(
        "jobs.html",
        {
            "request": request,
            "jobs": jobs,
            "hosts": hosts,
        },
    )


@app.post("/ui/jobs/create")
async def ui_create_job(request: Request, db: Session = Depends(get_db), username: str = Depends(get_current_username)):
    """
    Обработка формы “Создать задачу” с /ui/jobs.
    """
    form = await request.form()
    host_id = form.get("host_id")

    if not host_id:
        raise HTTPException(status_code=400, detail="host_id is required")

    _create_job_order_for_host(host_id, db)

    return RedirectResponse(url="/ui/jobs", status_code=303)


@app.get("/ui/jobs/{job_id}", response_class=HTMLResponse)
def ui_job_detail(job_id: str, request: Request, db: Session = Depends(get_db), username: str = Depends(get_current_username)):
    """
    Детальная страница задачи: summary + список файлов.
    """
    job = db.query(JobDB).filter(JobDB.id == job_id).first()
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")

    host = job.host
    files = (
        db.query(FileResultDB)
        .filter(FileResultDB.job_id == job_id)
        .order_by(FileResultDB.id)
        .all()
    )

    def sort_key(f: FileResultDB):
        priority = 2
        if f.status == "error":
            priority = 0
        elif f.status in ("changed", "skipped"):
            priority = 1
        return (priority, f.src)

    files_sorted = sorted(files, key=sort_key)

    return templates.TemplateResponse(
        "job_detail.html",
        {
            "request": request,
            "job": job,
            "host": host,
            "files": files_sorted,
            "job_id": job_id,
        },
    )


# --- Веб-интерфейс: links (список, создание, редактирование, удаление) ---

@app.get("/ui/links", response_class=HTMLResponse)
def ui_links(request: Request, db: Session = Depends(get_db), username: str = Depends(get_current_username)):
    """
    Список links + форма создания нового link для выбранного хоста.
    """
    hosts = db.query(HostDB).order_by(HostDB.id).all()
    links = (
        db.query(LinkDB)
        .order_by(LinkDB.host_id, LinkDB.name)
        .all()
    )

    return templates.TemplateResponse(
        "links.html",
        {
            "request": request,
            "hosts": hosts,
            "links": links,
        },
    )


@app.get("/ui/copy", response_class=HTMLResponse)
def ui_copy(
    request: Request,
    db: Session = Depends(get_db),
    username: str = Depends(get_current_username),
):
    """
    Вкладка "Копирование": список links слева, детали и управление справа.
    """
    links = (
        db.query(LinkDB)
        .order_by(LinkDB.host_id, LinkDB.name)
        .all()
    )
    return templates.TemplateResponse(
        "copy.html",
        {
            "request": request,
            "links": links,
        },
    )



@app.post("/ui/links/create")
async def ui_create_link(request: Request, db: Session = Depends(get_db), username: str = Depends(get_current_username)):
    """
    Обработка формы создания новой связи (link).
    """
    form = await request.form()
    host_id = form.get("host_id")
    name = form.get("name") or "New link"
    src = form.get("src")
    dst = form.get("dst")

    enabled = form.get("enabled") == "on"
    overwrite = form.get("overwrite") == "on"
    verify_size = form.get("verify_size") == "on"
    verify_mtime = form.get("verify_mtime") == "on"
    integrity_mode = form.get("integrity_mode") or "none"

    min_files_expected = _parse_int(form.get("min_files_expected"))
    max_files_expected = _parse_int(form.get("max_files_expected"))
    min_total_bytes = _parse_int(form.get("min_total_bytes"))
    max_total_bytes = _parse_int(form.get("max_total_bytes"))
    max_file_age_days = _parse_int(form.get("max_file_age_days"))

    if not host_id or not src or not dst:
        raise HTTPException(status_code=400, detail="host_id, src and dst are required")

    link_id = f"link-{uuid4()}"

    link = LinkDB(
        id=link_id,
        host_id=host_id,
        name=name,
        src=src,
        dst=dst,
        enabled=enabled,
        run_mode="run",
        overwrite=overwrite,
        verify_size=verify_size,
        verify_mtime=verify_mtime,
        integrity_mode=integrity_mode,
        min_files_expected=min_files_expected,
        max_files_expected=max_files_expected,
        min_total_bytes=min_total_bytes,
        max_total_bytes=max_total_bytes,
        max_file_age_days=max_file_age_days,
    )
    db.add(link)
    db.commit()

    print(f"[SERVER] created link {link_id} for host {host_id}: {src} -> {dst}")

    return RedirectResponse(url="/ui/copy", status_code=303)



@app.get("/ui/links/new", response_class=HTMLResponse)
def ui_new_link(
    request: Request,
    db: Session = Depends(get_db),
    username: str = Depends(get_current_username),
):
    """
    Создание новой связи.
    Используем тот же шаблон, что и для редактирования (link_edit.html),
    но подставляем "пустой" объект link и флаг is_new=True.
    По умолчанию новая связь не активна (enabled=False).
    """
    hosts = db.query(HostDB).order_by(HostDB.id).all()

    class DummyLink:
        pass

    link = DummyLink()
    link.id = ""
    link.name = ""
    link.src = ""
    link.dst = ""
    link.host = None
    link.host_id = hosts[0].id if hosts else ""
    link.enabled = False
    link.overwrite = False
    link.integrity_mode = "none"
    link.verify_size = True
    link.verify_mtime = True
    link.max_file_age_days = None
    link.min_files_expected = None
    link.max_files_expected = None
    link.min_total_bytes = None
    link.max_total_bytes = None
    link.schedule_days_of_week = None
    link.schedule_days_of_month = None
    link.schedule_time = None

    return templates.TemplateResponse(
        "link_edit.html",
        {
            "request": request,
            "link": link,
            "hosts": hosts,
            "is_new": True,
        },
    )


@app.get("/ui/links/{link_id}/edit", response_class=HTMLResponse)
def ui_edit_link(link_id: str, request: Request, db: Session = Depends(get_db), username: str = Depends(get_current_username)):
    """
    Страница редактирования одного link.
    """
    link = db.query(LinkDB).filter(LinkDB.id == link_id).first()
    if link is None:
        raise HTTPException(status_code=404, detail="Link not found")

    hosts = db.query(HostDB).order_by(HostDB.id).all()

    return templates.TemplateResponse(
        "link_edit.html",
        {
            "request": request,
            "link": link,
            "hosts": hosts,
        },
    )


@app.post("/ui/links/{link_id}/update")
async def ui_update_link(link_id: str, request: Request, db: Session = Depends(get_db), username: str = Depends(get_current_username)):
    """
    Обработка формы редактирования link.
    """
    link = db.query(LinkDB).filter(LinkDB.id == link_id).first()
    if link is None:
        raise HTTPException(status_code=404, detail="Link not found")

    form = await request.form()

    host_id = form.get("host_id")
    name = form.get("name") or "New link"
    src = form.get("src")
    dst = form.get("dst")

    enabled = form.get("enabled") == "on"
    overwrite = form.get("overwrite") == "on"
    verify_size = form.get("verify_size") == "on"
    verify_mtime = form.get("verify_mtime") == "on"
    integrity_mode = form.get("integrity_mode") or "none"

    min_files_expected = _parse_int(form.get("min_files_expected"))
    max_files_expected = _parse_int(form.get("max_files_expected"))
    min_total_bytes = _parse_int(form.get("min_total_bytes"))
    max_total_bytes = _parse_int(form.get("max_total_bytes"))
    max_file_age_days = _parse_int(form.get("max_file_age_days"))

    if not host_id or not src or not dst:
        raise HTTPException(status_code=400, detail="host_id, src and dst are required")

    # обновляем поля
    link.host_id = host_id
    link.name = name
    link.src = src
    link.dst = dst
    link.enabled = enabled
    link.overwrite = overwrite
    link.verify_size = verify_size
    link.verify_mtime = verify_mtime
    link.integrity_mode = integrity_mode
    link.min_files_expected = min_files_expected
    link.max_files_expected = max_files_expected
    link.min_total_bytes = min_total_bytes
    link.max_total_bytes = max_total_bytes
    link.max_file_age_days = max_file_age_days

    db.commit()

    print(f"[SERVER] updated link {link_id}")

    return RedirectResponse(url="/ui/copy", status_code=303)



@app.post("/ui/links/{link_id}/copy-now")
def ui_link_copy_now(
    link_id: str,
    request: Request,
    db: Session = Depends(get_db),
    username: str = Depends(get_current_username),
):
    """
    Кнопка «Копировать сейчас» — создаём задачу для хоста
    вне зависимости от планировщика (но только если ссылка существует).
    При необходимости можно временно включить ссылку.
    """
    link = db.query(LinkDB).filter(LinkDB.id == link_id).first()
    if link is None:
        raise HTTPException(status_code=404, detail="Link not found")

    # Если совсем отключена — временно включаем
    if not link.enabled:
        link.enabled = True
    _create_job_order_for_host(link.host_id, db)
    db.commit()
    return RedirectResponse(url="/ui/copy", status_code=303)


@app.post("/ui/links/{link_id}/activate")
def ui_link_activate(
    link_id: str,
    request: Request,
    db: Session = Depends(get_db),
    username: str = Depends(get_current_username),
):
    """
    Кнопка «Копировать» — делаем связь активной (enabled=True),
    чтобы она участвовала в планировщике и обычных заданиях.
    """
    link = db.query(LinkDB).filter(LinkDB.id == link_id).first()
    if link is None:
        raise HTTPException(status_code=404, detail="Link not found")

    link.enabled = True
    db.commit()
    return RedirectResponse(url="/ui/copy", status_code=303)


@app.post("/ui/links/{link_id}/deactivate")
def ui_link_deactivate(
    link_id: str,
    request: Request,
    db: Session = Depends(get_db),
    username: str = Depends(get_current_username),
):
    """
    Кнопка «Не копировать» — выключаем связь (enabled=False),
    даже если время по планировщику подошло.
    """
    link = db.query(LinkDB).filter(LinkDB.id == link_id).first()
    if link is None:
        raise HTTPException(status_code=404, detail="Link not found")

    link.enabled = False
    db.commit()
    return RedirectResponse(url="/ui/copy", status_code=303)



@app.get("/ui/links/{link_id}/schedule", response_class=HTMLResponse)
def ui_link_schedule(
    link_id: str,
    request: Request,
    db: Session = Depends(get_db),
    username: str = Depends(get_current_username),
):
    """
    Страница настроек планировщика для связи.
    """
    link = db.query(LinkDB).filter(LinkDB.id == link_id).first()
    if link is None:
        raise HTTPException(status_code=404, detail="Link not found")

    return templates.TemplateResponse(
        "link_schedule.html",
        {
            "request": request,
            "link": link,
        },
    )


@app.post("/ui/links/{link_id}/schedule", response_class=HTMLResponse)
async def ui_link_schedule_save(
    link_id: str,
    request: Request,
    db: Session = Depends(get_db),
    username: str = Depends(get_current_username),
):
    """
    Сохранение настроек планировщика для связи.
    """
    link = db.query(LinkDB).filter(LinkDB.id == link_id).first()
    if link is None:
        raise HTTPException(status_code=404, detail="Link not found")

    form = await request.form()
    # Дни недели
    dows = form.getlist("days_of_week")
    days_of_week = ",".join(sorted(set(dows))) if dows else None
    # Дни месяца
    days_of_month_raw = form.get("days_of_month") or ""
    days_of_month_raw = days_of_month_raw.strip()
    days_of_month = days_of_month_raw or None
    # Время
    schedule_time = form.get("schedule_time") or None

    link.schedule_days_of_week = days_of_week
    link.schedule_days_of_month = days_of_month
    link.schedule_time = schedule_time

    db.commit()
    return RedirectResponse(url=f"/ui/links/{link_id}/schedule", status_code=303)


@app.post("/ui/links/{link_id}/delete")
async def ui_delete_link(link_id: str, request: Request, db: Session = Depends(get_db), username: str = Depends(get_current_username)):
    """
    Удаление link.
    """
    link = db.query(LinkDB).filter(LinkDB.id == link_id).first()
    if link is None:
        raise HTTPException(status_code=404, detail="Link not found")

    db.delete(link)
    db.commit()

    print(f"[SERVER] deleted link {link_id}")

    return RedirectResponse(url="/ui/copy", status_code=303)
