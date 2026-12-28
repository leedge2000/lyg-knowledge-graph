"""服务配置：全部从环境变量读取，默认值仅用于本地开发。"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """环境变量配置。

    默认值指向本地容器，生产环境必须通过环境变量覆盖。
    """

    model_config = SettingsConfigDict(
        env_file=(".env.lyg", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # 存储
    database_url: str = "postgresql://postgres@127.0.0.1:5432/lyg_kg"
    neo4j_uri: str = "bolt://127.0.0.1:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = "neo4j"

    # 鉴权：未配置 Key 且未允许匿名时，受保护接口一律 503
    api_key: str | None = Field(default=None, alias="SEMANTICA_API_KEY")
    allow_anonymous: bool = Field(default=False, alias="SEMANTICA_ALLOW_ANONYMOUS")

    # 服务
    host: str = "127.0.0.1"
    port: int = 8080
    title: str = "粮油产业多维知识图谱 API"
    version: str = "0.1.0"

    # 依赖探测超时，避免依赖故障拖垮接口
    dependency_timeout_seconds: float = 3.0

    # 大模型（可选）：未配置 Key 时，入库流程跳过模型抽取，仅做规则切分
    llm_api_key: str | None = Field(default=None, alias="LLM_API_KEY")
    llm_base_url: str = Field(
        default="https://ark.cn-beijing.volces.com/api/plan/v3", alias="LLM_BASE_URL")
    llm_model: str = Field(default="doubao-seed-2-1-pro-260915", alias="LLM_MODEL")


settings = Settings()