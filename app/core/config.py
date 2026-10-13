from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "SmartOps-Agent"
    version: str = "0.1.0"
    debug: bool = False
    host: str = "0.0.0.0"
    port: int = 8000

    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_user: str = "smartops"
    postgres_password: str = "smartops_dev"
    postgres_db: str = "smartops"
    postgres_test_db: str = "smartops_test"

    # LLM 配置。api_key 用 SecretStr：repr/日志里只会看到 **********，不会露出明文。
    # 默认 None 表示"未配置"，由 app/core/llm.py 在使用点拒绝，而不是在导入期失败。
    llm_model: str = "glm-4-plus"
    zhipuai_api_key: SecretStr | None = None
    zhipuai_api_base: str = "https://open.bigmodel.cn/api/paas/v4"

    @property
    def database_url(self) -> str:
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def test_database_url(self) -> str:
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_test_db}"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
