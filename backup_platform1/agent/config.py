# agent/config.py
from __future__ import annotations

import json
from pathlib import Path
from typing import List, Tuple

from core.models import Host, Link, LinkSettings


def load_config(path: Path) -> Tuple[Host, List[Link]]:
    """
    Загружает конфиг агента из JSON.
    Формат см. в файле agent_config.json (пример ниже).
    """
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")

    data = json.loads(path.read_text(encoding="utf-8"))

    host_data = data.get("host") or {}
    host = Host(
        id=host_data.get("id", "host-1"),
        name=host_data.get("name", "unnamed-host"),
        os=host_data.get("os", "unknown"),
        agent_version=host_data.get("agent_version"),
        last_seen=None,
        enabled=host_data.get("enabled", True),
    )

    links_data = data.get("links") or []
    links: List[Link] = []

    for link_data in links_data:
        settings_data = link_data.get("settings") or {}
        settings = LinkSettings(
            run_mode=settings_data.get("run_mode", "run"),
            overwrite=settings_data.get("overwrite", False),
            verify_size=settings_data.get("verify_size", True),
            verify_mtime=settings_data.get("verify_mtime", True),
            # Остальные поля можно оставить по умолчанию
        )

        link = Link(
            id=link_data.get("id"),
            name=link_data.get("name", link_data.get("id", "unnamed-link")),
            src=Path(link_data["src"]),
            dst=Path(link_data["dst"]),
            settings=settings,
            enabled=link_data.get("enabled", True),
        )
        links.append(link)

    return host, links
