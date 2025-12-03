# server/schemas.py
from __future__ import annotations

from datetime import datetime
from typing import Optional, List

from pydantic import BaseModel


class HostHeartbeat(BaseModel):
    host_id: str
    name: str
    os: str
    agent_version: Optional[str] = None


class JobOrder(BaseModel):
    job_id: str
    host_id: str
    mode: str


class FileResultIn(BaseModel):
    job_id: str
    link_id: str
    src: str
    dst: str

    status: str
    size_bytes: int
    mtime_src: Optional[datetime] = None
    mtime_dst: Optional[datetime] = None

    message: Optional[str] = None
    created_at: datetime


class JobSummaryIn(BaseModel):
    job_id: str
    host_id: str
    status: str
    total_files: int
    total_bytes: int
    ok_files: int
    warning_files: int
    error_files: int
    created_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    error_message: Optional[str] = None


class LinkOut(BaseModel):
    """
    То, что сервер отдаёт агенту для описания одной связи.
    """
    id: str
    host_id: str
    name: str
    src: str
    dst: str
    enabled: bool = True

    run_mode: str = "run"
    overwrite: bool = False
    verify_size: bool = True
    verify_mtime: bool = True
    integrity_mode: str = "none"

    min_files_expected: Optional[int] = None
    max_files_expected: Optional[int] = None
    min_total_bytes: Optional[int] = None
    max_total_bytes: Optional[int] = None
    max_file_age_days: Optional[int] = None
