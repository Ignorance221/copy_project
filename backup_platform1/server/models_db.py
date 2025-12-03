# server/models_db.py
from __future__ import annotations

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    BigInteger,
    String,
    Text,
    func,
)
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()


class HostDB(Base):
    __tablename__ = "hosts"

    id = Column(String, primary_key=True, index=True)  # host_id
    name = Column(String, nullable=False)
    os = Column(String, nullable=False)
    agent_version = Column(String, nullable=True)
    last_seen = Column(DateTime(timezone=True), nullable=True)
    enabled = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    jobs = relationship("JobDB", back_populates="host")
    links = relationship("LinkDB", back_populates="host")


class JobDB(Base):
    __tablename__ = "jobs"

    id = Column(String, primary_key=True, index=True)  # job_id
    host_id = Column(String, ForeignKey("hosts.id"), nullable=False, index=True)

    status = Column(String, nullable=False)

    total_files = Column(Integer, nullable=False, default=0)
    total_bytes = Column(BigInteger, nullable=False, default=0)
    ok_files = Column(Integer, nullable=False, default=0)
    warning_files = Column(Integer, nullable=False, default=0)
    error_files = Column(Integer, nullable=False, default=0)

    created_at = Column(DateTime(timezone=True), nullable=False)
    started_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)

    error_message = Column(Text, nullable=True)

    host = relationship("HostDB", back_populates="jobs")
    files = relationship("FileResultDB", back_populates="job", cascade="all, delete-orphan")


class FileResultDB(Base):
    __tablename__ = "file_results"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    job_id = Column(String, ForeignKey("jobs.id"), nullable=False, index=True)

    link_id = Column(String, nullable=False)
    src = Column(Text, nullable=False)
    dst = Column(Text, nullable=False)
    status = Column(String, nullable=False)

    size_bytes = Column(BigInteger, nullable=False, default=0)
    mtime_src = Column(DateTime(timezone=True), nullable=True)
    mtime_dst = Column(DateTime(timezone=True), nullable=True)

    message = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False)

    job = relationship("JobDB", back_populates="files")


class LinkDB(Base):
    __tablename__ = "links"

    id = Column(String, primary_key=True, index=True)  # link_id
    host_id = Column(String, ForeignKey("hosts.id"), nullable=False, index=True)

    name = Column(String, nullable=False)
    src = Column(Text, nullable=False)
    dst = Column(Text, nullable=False)
    enabled = Column(Boolean, nullable=False, default=True)

    run_mode = Column(String, nullable=False, default="run")
    overwrite = Column(Boolean, nullable=False, default=False)
    verify_size = Column(Boolean, nullable=False, default=True)
    verify_mtime = Column(Boolean, nullable=False, default=True)
    integrity_mode = Column(String, nullable=False, default="none")
    # Настройки планировщика (упрощённый cron на уровне ссылок)
    # Дни недели: строка вида "mon,tue,fri" или None/"" — любой день
    schedule_days_of_week = Column(String, nullable=True)
    # Дни месяца: строка "1,10,20" или None/"" — любой день
    schedule_days_of_month = Column(String, nullable=True)
    # Время суток: строка "HH:MM" (например "12:00")
    schedule_time = Column(String, nullable=True)
    # Последний запуск по расписанию (для защиты от повторов в ту же минуту)
    schedule_last_run_at = Column(DateTime(timezone=True), nullable=True)


    min_files_expected = Column(Integer, nullable=True)
    max_files_expected = Column(Integer, nullable=True)
    min_total_bytes = Column(BigInteger, nullable=True)
    max_total_bytes = Column(BigInteger, nullable=True)
    max_file_age_days = Column(Integer, nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    host = relationship("HostDB", back_populates="links")
