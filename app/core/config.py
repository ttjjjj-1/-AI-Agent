from functools import lru_cache
from urllib.parse import quote_plus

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
    llm_model: str = "glm-4.6v"
    zhipuai_api_key: SecretStr | None = None
    zhipuai_api_base: str = "https://open.bigmodel.cn/api/paas/v4"

    # RAG 嵌入配置（§12.5 决定一）。走的是同一个 zhipuai_api_base 与同一把 key：
    # embeddings 与 chat 是兼容端点下的两个路径，所以这里不新增凭据、不新增 base_url。
    # dimensions 定 1024 而不是厂商默认 2048，理由是"换维度必须重建全库"，且当前 48 块
    # 语料买不到高维的可分辨性；触发重估的条件写在 docs/rag-design.md §12.5。
    # gt=0 与 llm_*_timeout 同理：0 不是"最小维度"而是"无维度"，宁可在启动时就拒。
    embedding_model: str = "embedding-3"
    embedding_dimensions: int = Field(default=1024, gt=0)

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

    def _postgres_conninfo(self, database: str) -> str:
        """psycopg3 的 DSN：与 SQLAlchemy 的 asyncpg URL 是两套驱动，不能混用。

        用户名/密码显式 percent-encode，避免密码里的 `@`/`:` 把 DSN 拆坏。
        """
        user = quote_plus(self.postgres_user)
        password = quote_plus(self.postgres_password)
        return (
            f"postgresql://{user}:{password}@"
            f"{self.postgres_host}:{self.postgres_port}/{database}"
        )

    @property
    def postgres_conninfo(self) -> str:
        return self._postgres_conninfo(self.postgres_db)

    @property
    def test_postgres_conninfo(self) -> str:
        return self._postgres_conninfo(self.postgres_test_db)


@lru_cache
def get_settings() -> Settings:
    return Settings()
