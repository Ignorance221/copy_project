# server/db.py
from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# !!! ОТРЕДАКТИРУЙ ПОД СВОЮ БД !!!
# Пример, если ты сделал:
#   база: backup_platform
#   пользователь: postgres
#   пароль: mypassword
#
# Тогда:
# DATABASE_URL = "postgresql+psycopg2://postgres:mypassword@localhost:5432/backup_platform"

DATABASE_URL = "postgresql+psycopg2://postgres:Test12345@localhost:5432/backup_platform"

# Движок SQLAlchemy
engine = create_engine(
    DATABASE_URL,
    echo=False,   # можно True, чтобы видеть SQL-запросы в консоли
    future=True,
)

# Фабрика сессий
SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    future=True,
)


def get_db():
    """
    Зависимость для FastAPI: даёт сессию БД в эндпоинт и закрывает её после.
    Используется в server/main.py: Depends(get_db)
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
