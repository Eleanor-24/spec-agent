"""集中配置。

设计原则：启动时校验，失败优于带病运行（fail closed）。
所有密钥只从环境变量 / .env 读取，代码里不存在任何密钥字面量。
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ---- 运行环境 ----
    app_env: str = "development"
    app_version: str = "0.1.7"
    log_level: str = "INFO"

    # ---- 对话模型 ----
    llm_base_url: str = "https://api.deepseek.com"
    llm_api_key: str = ""
    llm_model: str = "deepseek-chat"
    llm_timeout_s: float = Field(default=90.0, gt=0, le=600)
    llm_temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    llm_max_tokens: int = Field(default=2048, ge=128, le=32768)

    # ---- 向量模型 ----
    embed_base_url: str = "https://api.siliconflow.cn/v1"
    embed_api_key: str = ""
    embed_model: str = "BAAI/bge-m3"
    embed_dim: int = Field(default=1024, ge=64, le=8192)
    embed_batch: int = Field(default=16, ge=1, le=128)

    # ---- 存储 ----
    pg_dsn: str = "postgresql://hydro:hydro_dev_pwd@127.0.0.1:5433/hydro"
    pg_pool_min: int = Field(default=2, ge=1, le=50)
    pg_pool_max: int = Field(default=10, ge=1, le=100)
    pg_pool_timeout_s: float = Field(default=5.0, gt=0, le=60)

    redis_url: str = "redis://127.0.0.1:6380/0"

    # ---- 检索 ----
    top_k: int = Field(default=5, ge=1, le=50)
    candidate_k: int = Field(default=12, ge=1, le=200)
    rrf_k: int = Field(default=60, ge=1, le=1000)
    vector_min_score: float = Field(default=0.25, ge=-1.0, le=1.0)

    # 严格输出：模型正文先在内存里校验数字来源，通过后才外发。
    # 关掉它可以获得"边生成边输出"的最低延迟，代价是无来源数字会直接流到前端。
    strict_output_validation: bool = True

    # 检索适用范围：只召回这些 scope 的文档（逗号分隔）。
    # 留空表示不过滤（全库检索），此时不同地区的规范会互相干扰，需要靠冲突提示兜底。
    retrieval_scopes: str = "通用,一般地区"

    # ---- 候选池重排（Cross-Encoder）----
    # RRF 之后、返回 top_k 之前，用 bge-reranker 对候选池再排一次。
    # 只重排候选池（默认 12 条），成本可控；失败自动退回 RRF 顺序。
    rerank_enabled: bool = True
    rerank_model: str = "BAAI/bge-reranker-v2-m3"
    rerank_candidates: int = Field(default=12, ge=2, le=50)
    rerank_timeout_s: float = Field(default=3.0, gt=0, le=30)

    # ---- 问答缓存（Redis）----
    cache_enabled: bool = True
    cache_ttl_s: int = 7 * 24 * 3600
    # 命名空间：同一台 Redis 可能被多个项目共用，缓存键必须隔离
    cache_namespace: str = "spec-agent"

    # 成本核算单价（元 / 千 token）。按需改成实际合同价。
    llm_price_input_per_1k: float = 0.002
    llm_price_output_per_1k: float = 0.008
    embed_price_per_1k: float = 0.0005

    # 四预参数：工期预报的取数窗口（天）
    forecast_window_days: int = Field(default=30, ge=7, le=180)
    # 预警阈值：试块富余系数下限
    strength_min_factor: float = Field(default=1.05, ge=0.8, le=2.0)
    # 预警阈值：单元工程优良率下限（%）
    excellent_rate_min: float = Field(default=90.0, ge=0, le=100)

    @property
    def scope_list(self) -> list[str]:
        return [s.strip() for s in self.retrieval_scopes.split(",") if s.strip()]

    # ---- 路径 ----
    corpus_dir: Path = ROOT / "corpus"
    migrations_dir: Path = ROOT / "migrations"

    # ---- 请求限制 ----
    max_messages: int = Field(default=24, ge=1, le=100)
    max_question_chars: int = Field(default=2000, ge=1, le=20000)
    sse_heartbeat_s: float = Field(default=15.0, gt=0, le=120)
    request_timeout_s: float = Field(default=180.0, gt=0, le=1800)

    # ------------------------------------------------------------------
    @property
    def is_production(self) -> bool:
        return self.app_env.lower() in ("production", "prod")

    def validate_runtime(self) -> None:
        """启动前校验。生产环境缺任何一项都直接拒绝启动。"""
        errors: list[str] = []

        if self.app_env.lower() not in ("development", "dev", "test", "production", "prod"):
            errors.append(f"APP_ENV 取值非法: {self.app_env}")
        if not self.llm_api_key:
            errors.append("缺少 LLM_API_KEY")
        if not self.embed_api_key:
            errors.append("缺少 EMBED_API_KEY（RAG 必须有向量模型）")
        if self.pg_pool_min > self.pg_pool_max:
            errors.append("PG_POOL_MIN 不能大于 PG_POOL_MAX")
        if self.embed_dim <= 0:
            errors.append("EMBED_DIM 必须为正数")

        if self.is_production:
            if self.app_env == "development":
                errors.append("生产环境不应使用 development 配置")
            if "hydro_dev_pwd" in self.pg_dsn:
                errors.append("生产环境禁止使用开发库口令")

        if errors:
            raise ValueError("配置校验失败：" + "；".join(errors))

    def masked(self) -> dict:
        """用于日志输出，绝不打印明文密钥。"""
        return {
            "app_env": self.app_env,
            "version": self.app_version,
            "llm_model": self.llm_model,
            "llm_base_url": self.llm_base_url,
            "embed_model": self.embed_model,
            "embed_dim": self.embed_dim,
            "pg_dsn": self.pg_dsn.split("@")[-1],
            "top_k": self.top_k,
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    settings = Settings()
    settings.validate_runtime()
    return settings
