"""法律要件式咨询系统后端包。

这里只放项目级路径常量与版本号，业务逻辑一律放在 `services/` 与 `routers/` 下，
避免各模块各自拼接 `Path(...)` 造成路径漂移。
"""

from __future__ import annotations

import os
from pathlib import Path

__version__ = "0.1.0-phase1"

# backend/app
PACKAGE_DIR = Path(__file__).resolve().parent
# backend
BACKEND_DIR = PACKAGE_DIR.parent
# lawer/（仓库根目录）
ROOT_DIR = BACKEND_DIR.parent

CONFIG_DIR = ROOT_DIR / "config"
DATA_DIR = ROOT_DIR / "data"
PROMPTS_DIR = PACKAGE_DIR / "prompts"
REQUIREMENTS_DIR = CONFIG_DIR / "requirements"
LAWYERS_FILE = CONFIG_DIR / "lawyers.yaml"
USER_DICT_FILE = DATA_DIR / "legal_terms.txt"

# 默认法条库目录，可用环境变量 LAW_DIR 覆盖（相对路径按仓库根目录解析）
DEFAULT_LAW_DIR = DATA_DIR / "laws"

APP_NAME = "法律要件式咨询系统"


def resolve_repo_path(raw: str | os.PathLike[str] | None) -> Path:
    """把配置中的路径解析为绝对路径：相对路径一律相对仓库根目录。"""
    if raw is None or str(raw).strip() == "":
        return DEFAULT_LAW_DIR
    path = Path(str(raw).strip())
    if not path.is_absolute():
        path = ROOT_DIR / path
    return path


def law_dir() -> Path:
    """返回当前生效的法条库目录。"""
    return resolve_repo_path(os.getenv("LAW_DIR"))


__all__ = [
    "APP_NAME",
    "BACKEND_DIR",
    "CONFIG_DIR",
    "DATA_DIR",
    "DEFAULT_LAW_DIR",
    "LAWYERS_FILE",
    "PACKAGE_DIR",
    "PROMPTS_DIR",
    "REQUIREMENTS_DIR",
    "ROOT_DIR",
    "USER_DICT_FILE",
    "__version__",
    "law_dir",
    "resolve_repo_path",
]
