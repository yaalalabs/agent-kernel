"""The ``trace``, ``guardrail`` and ``logging`` sections."""

from pydantic import BaseModel, Field


class _TraceConfig(BaseModel):
    enabled: bool = Field(default=False, description="Enable tracing")
    type: str = Field(
        default="langfuse",
        description="Tracing backend: a built-in short name (langfuse, openllmetry, logfire, cloudwatch) or a dotted path to a BaseTrace subclass",
    )


class _GuardrailParamConfig(BaseModel):
    enabled: bool = Field(default=False, description="Enable Guardrail")
    type: str = Field(
        default="openai",
        description="Guardrail backend: a built-in short name (openai, bedrock, walledai) or a dotted path to an InputGuardrail/OutputGuardrail subclass",
    )
    pii: bool = Field(default=True, description="Enable PII redaction/unmasking (WalledAI only)")
    config_path: str | None = Field(default=None, description="Path to guardrail configuration file (OpenAI only)")
    model: str | None = Field(
        default="gpt-6-luna",
        description="Not used by the built-in OpenAI guardrail, whose checks take their models from the config_path file; left for custom guardrails",
    )
    id: str | None = Field(default=None, description="AWS Bedrock guardrail ID (Bedrock only)")
    version: str | None = Field(default="DRAFT", description="AWS Bedrock guardrail version (Bedrock only)")


class _GuardrailConfig(BaseModel):
    input: _GuardrailParamConfig = Field(description="Input Guardrail configuration", default_factory=_GuardrailParamConfig)
    output: _GuardrailParamConfig = Field(description="Output Guardrail configuration", default_factory=_GuardrailParamConfig)


class _LogLevelConfig(BaseModel):
    level: str | None = Field(
        default=None,
        pattern="^(TRACE|INFO|DEBUG|ERROR|WARNING|CRITICAL)$",
        description="Log level. Options: TRACE, DEBUG, INFO, WARNING, ERROR, CRITICAL",
    )


class _LoggingConfig(BaseModel):
    ak: _LogLevelConfig = Field(description="Agent Kernel logging configuration", default_factory=_LogLevelConfig)
    system: _LogLevelConfig = Field(description="System logging configuration", default_factory=_LogLevelConfig)
