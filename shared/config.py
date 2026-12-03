import os
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILENAMES = ("env.txt", ".env")
POSTGRESQL_URL_PREFIXES = ("postgresql://", "postgresql+psycopg://")


def parse_key_value_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values

    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip().lstrip("\ufeff")] = value.strip().strip('"').strip("'")
    return values


def load_env_file_values(project_root: Path = PROJECT_ROOT) -> dict[str, str]:
    file_values: dict[str, str] = {}
    for filename in ENV_FILENAMES:
        file_values.update(parse_key_value_file(project_root / filename))
    return file_values


def load_config(defaults: dict[str, str], project_root: Path = PROJECT_ROOT) -> dict[str, str]:
    file_values = load_env_file_values(project_root)
    config: dict[str, str] = {}
    for key, default in defaults.items():
        config[key] = os.getenv(key, file_values.get(key, default))
    return config


def to_bool(raw: str) -> bool:
    return str(raw or "").strip().lower() in {"1", "true", "yes", "on"}


def get_value(key: str, default: str = "", project_root: Path = PROJECT_ROOT) -> str:
    file_values = load_env_file_values(project_root)
    return os.getenv(key, file_values.get(key, default))


def get_database_url(*, for_psycopg: bool = False, project_root: Path = PROJECT_ROOT) -> str:
    database_url = get_value("DATABASE_URL", project_root=project_root).strip()
    if not database_url:
        raise RuntimeError(
            "DATABASE_URL is missing. Expected in env.txt, .env, or as an environment variable."
        )
    if not database_url.startswith(POSTGRESQL_URL_PREFIXES):
        raise RuntimeError(
            "Invalid DATABASE_URL. Allowed: postgresql:// or postgresql+psycopg://"
        )
    if for_psycopg and database_url.startswith("postgresql+psycopg://"):
        return "postgresql://" + database_url[len("postgresql+psycopg://") :]
    return database_url
