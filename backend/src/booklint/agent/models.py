import asyncio
import os
import tomllib
from decimal import Decimal
from pathlib import Path
from typing import Literal, Self

from langchain.agents.middleware import wrap_model_call
from langchain_core.language_models import BaseChatModel
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    ValidationError,
    model_validator,
)


class ConfigurationError(ValueError):
    pass


class ModelSpec(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, str_strip_whitespace=True, allow_inf_nan=False
    )
    id: str = Field(min_length=1)
    provider: Literal[
        "chatgpt",
        "openai",
        "openai-compatible",
        "anthropic",
        "google-genai",
        "deepseek",
        "ollama",
    ]
    reasoning_effort: Literal["low", "medium", "high", "xhigh", "max"] | None = Field(
        default_factory=lambda data: (
            "medium" if data.get("provider") == "chatgpt" else None
        ),
        exclude_if=lambda v: v is None,
    )
    model: str = Field(min_length=1)
    api_key_env: str | None = Field(default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    base_url: HttpUrl | None = None
    max_concurrency_per_tenant: int = Field(gt=0, strict=True)
    request_timeout_seconds: int = Field(default=300, gt=0, strict=True)
    context_window: int = Field(default=32768, ge=4096, strict=True)
    # Accept legacy settings without exporting prices to new runs.
    input_usd_per_million: Decimal | None = Field(default=None, ge=0, exclude=True)
    output_usd_per_million: Decimal | None = Field(default=None, ge=0, exclude=True)

    @model_validator(mode="after")
    def check_endpoint(self) -> Self:
        if self.provider == "chatgpt":
            if self.base_url or self.api_key_env:
                raise ValueError("ChatGPT uses local OAuth only")
            return self
        if self.reasoning_effort is not None:
            raise ValueError("reasoning_effort requires the ChatGPT provider")
        if self.base_url and (
            self.provider not in {"ollama", "openai-compatible"}
            or self.base_url.username
            or self.base_url.password
            or self.base_url.query
            or self.base_url.fragment
        ):
            raise ValueError("invalid endpoint")
        if self.provider == "openai-compatible" and not self.base_url:
            raise ValueError("missing endpoint")
        if (
            self.provider not in {"ollama", "openai-compatible"}
            and not self.api_key_env
        ):
            raise ValueError("missing credential reference")
        if self.provider == "ollama" and self.api_key_env:
            raise ValueError("unsupported credential")
        return self


def model_timeout(spec: ModelSpec):
    # Innermost middleware: context preparation and semaphore waits are outside.
    @wrap_model_call
    async def timed_call(request, handler):
        async with asyncio.timeout(spec.request_timeout_seconds):
            return await handler(request)

    return timed_call


class Selection(BaseModel):
    main: ModelSpec
    subagent: ModelSpec
    compression: ModelSpec


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    default_model: str
    models: list[ModelSpec]
    instructions: str = ""

    @model_validator(mode="after")
    def check_pool(self) -> Self:
        ids = {item.id for item in self.models}
        if len(ids) != len(self.models) or self.default_model not in ids:
            raise ValueError("invalid model ids")
        return self

    def resolve(
        self,
        main: str | None = None,
        subagent: str | None = None,
        compression: str | None = None,
    ) -> Selection:
        pool = {item.id: item for item in self.models}
        primary = self.default_model if main is None else main
        try:
            return Selection(
                main=pool[primary],
                subagent=pool[primary if subagent is None else subagent],
                compression=pool[primary if compression is None else compression],
            )
        except KeyError:
            raise ConfigurationError("所选模型不在模型池中") from None


def load_settings(directory: Path) -> Settings:
    try:
        data = tomllib.loads(
            (directory / "settings.toml").read_text(encoding="utf-8-sig")
        )
        prompt = directory / "BOOKLINT.md"
        return Settings(
            **data,
            instructions=prompt.read_text(encoding="utf-8-sig")
            if prompt.is_file()
            else "",
        )
    except (OSError, UnicodeError, tomllib.TOMLDecodeError, ValidationError, TypeError):
        # Pydantic errors may include credentials accidentally pasted into TOML.
        raise ConfigurationError(
            "请检查 settings.toml、模型条目和 BOOKLINT.md"
        ) from None


def create_model(spec: ModelSpec) -> BaseChatModel:
    if spec.provider == "chatgpt":
        from .chatgpt import create

        return create(spec)
    key = os.environ.get(spec.api_key_env, "").strip() if spec.api_key_env else None
    if key == "":
        raise ConfigurationError(f"未配置环境变量 {spec.api_key_env}")
    endpoint = str(spec.base_url).rstrip("/") if spec.base_url else None
    if spec.provider == "ollama":
        from langchain_ollama import ChatOllama

        return ChatOllama(model=spec.model, base_url=endpoint)
    if spec.provider == "anthropic":
        from langchain_anthropic import ChatAnthropic

        return ChatAnthropic(model=spec.model, api_key=key)
    if spec.provider == "google-genai":
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(model=spec.model, api_key=key, vertexai=False)
    if spec.provider == "deepseek":
        from langchain_deepseek import ChatDeepSeek

        return ChatDeepSeek(model=spec.model, api_key=key)
    from langchain_openai import ChatOpenAI

    # A keyless local endpoint must never inherit OPENAI_API_KEY.
    return ChatOpenAI(
        model=spec.model,
        api_key=key or "local-no-key",
        base_url=endpoint,
        use_responses_api=False,
    )
