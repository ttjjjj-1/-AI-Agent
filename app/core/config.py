from functools import lru_cache

from pydantic import Field, SecretStr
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

    # LLM 调用的时间上界。openai SDK 的默认值是 read=600s、max_retries=2，
    # 单次调用最坏 3×600s≈30 分钟；executor 最多 4 轮，整轮就没有可用上界了。
    # gt=0 是必要的：read=0 在 httpx 语义里不是"立刻超时"而是"不设超时"，
    # 一个手滑的 0 会把保护反向变成无界等待，所以宁可拒绝启动。
    llm_connect_timeout_s: float = Field(default=5.0, gt=0)
    llm_read_timeout_s: float = Field(default=60.0, gt=0)
    llm_max_retries: int = Field(default=1, ge=0)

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
