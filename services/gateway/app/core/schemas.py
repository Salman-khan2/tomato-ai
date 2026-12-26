"""OpenAI-compatible Pydantic v2 request and response schemas."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


def _strip_additional_properties(schema: dict[str, Any]) -> None:
    """Keep runtime extra='allow' while removing Swagger 'additionalProp1' clutter."""
    schema.pop("additionalProperties", None)


BASIC_CHAT_EXAMPLE: dict[str, Any] = {
    "model": "auto",
    "messages": [
        {
            "role": "user",
            "content": "Hello, explain what Tomato AI does.",
        }
    ],
    "stream": False,
}

CHAT_COMPLETION_OPENAPI_EXAMPLES: dict[str, Any] = {
    "basic": {
        "summary": "Basic chat completion",
        "description": "Minimal request using team policy auto-routing (`model: \"auto\"`). `stream` is optional and defaults to `false` (JSON response); change `stream` from `false` to `true` to enable SSE streaming ending with `data: [DONE]`.",
        "value": BASIC_CHAT_EXAMPLE,
    },
    "streaming": {
        "summary": "Streaming chat (SSE)",
        "description": "Returns Server-Sent Events (`text/event-stream`) chunks ending with `data: [DONE]`.",
        "value": {
            "model": "auto",
            "messages": [
                {
                    "role": "user",
                    "content": "List three benefits of an LLM gateway.",
                }
            ],
            "stream": True,
            "max_completion_tokens": 256,
        },
    },
    "tool_calling": {
        "summary": "Function / tool calling",
        "description": "OpenAI-compatible tool definitions with `tool_choice: \"auto\"`.",
        "value": {
            "model": "auto",
            "messages": [
                {
                    "role": "user",
                    "content": "Check the status of order ORD-1001.",
                }
            ],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "get_order_details",
                        "description": "Look up order details by order ID.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "order_id": {
                                    "type": "string",
                                    "description": "Order identifier such as ORD-1001.",
                                }
                            },
                            "required": ["order_id"],
                        },
                    },
                }
            ],
            "tool_choice": "auto",
        },
    },
    "registered_prompt": {
        "summary": "Registered prompt usage",
        "description": "Optional prompt-registry reference. Version defaults to the currently promoted version when omitted.",
        "value": {
            "model": "auto",
            "messages": [
                {
                    "role": "user",
                    "content": "Where is my refund?",
                }
            ],
            "prompt": {
                "name": "refund-resolution-agent",
                "variables": {
                    "brand": "Tomato",
                },
            },
        },
    },
}


class ChatCompletionMessage(BaseModel):
    """Single message in the OpenAI-compatible conversation history."""

    model_config = ConfigDict(
        extra="allow",
        json_schema_extra=_strip_additional_properties,
    )

    role: Literal["system", "developer", "user", "assistant", "tool", "function"] = Field(
        ...,
        description="Required. Speaker role for this message.",
        examples=["user"],
    )
    content: str | list[dict[str, Any]] | None = Field(
        default=None,
        description="Optional. Message text or multimodal content blocks (required for standard user/system prompts; may be omitted for assistant tool-call turns).",
        examples=["Hello, explain what Tomato AI does."],
    )
    name: str | None = Field(
        default=None,
        description="Optional. Participant or function name.",
    )
    tool_calls: list[dict[str, Any]] | None = Field(
        default=None,
        description="Optional. Tool calls emitted by an assistant message in multi-turn tool flows.",
    )
    tool_call_id: str | None = Field(
        default=None,
        description="Optional. Matching call ID when `role` is `tool`.",
    )


class PromptReference(BaseModel):
    """Optional reference to a team-owned prompt in the M6 Prompt Registry."""

    name: str | None = Field(
        default=None,
        min_length=1,
        max_length=120,
        description="Optional. Prompt name within the authenticated team.",
        examples=["refund-resolution-agent"],
    )
    id: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="Optional. Prompt UUID (alternative to `name`).",
    )
    version: int | None = Field(
        default=None,
        ge=1,
        description="Optional. Specific immutable version number; defaults to the promoted version.",
    )
    variables: dict[str, Any] = Field(
        default_factory=dict,
        description="Optional. Template variable values to render into the prompt.",
        examples=[{"brand": "Tomato"}],
    )


def _clean_chat_request_schema(schema: dict[str, Any]) -> None:
    """Keep runtime extra='allow' while presenting a clean basic example in OpenAPI."""
    schema.pop("additionalProperties", None)
    schema["example"] = BASIC_CHAT_EXAMPLE


class ChatCompletionRequest(BaseModel):
    """OpenAI-compatible request body for `POST /v1/chat/completions`.

    Required fields: `model` and `messages`. All other fields are optional.
    Additional OpenAI-compatible fields are still accepted at runtime.
    """

    model_config = ConfigDict(
        extra="allow",
        json_schema_extra=_clean_chat_request_schema,
    )

    model: str = Field(
        ...,
        min_length=1,
        max_length=200,
        description="Required. Use `\"auto\"` to route using the team's policy, or pass an explicit model (e.g. `\"gpt-5.4-mini\"`, `\"gemini-3.5-flash-lite\"`).",
        examples=["auto"],
    )
    messages: list[ChatCompletionMessage] = Field(
        ...,
        min_length=1,
        description="Required. Ordered conversation messages.",
        examples=[[{"role": "user", "content": "Hello, explain what Tomato AI does."}]],
    )
    temperature: float | None = Field(
        default=None,
        ge=0.0,
        le=2.0,
        description="Optional. Sampling temperature between 0.0 and 2.0.",
    )
    max_tokens: int | None = Field(
        default=None,
        gt=0,
        description="Optional. Legacy output token limit (automatically mapped to `max_completion_tokens` for OpenAI GPT-5 / o-series models).",
    )
    max_completion_tokens: int | None = Field(
        default=None,
        gt=0,
        description="Optional. Preferred maximum completion tokens (reasoning + visible output on OpenAI GPT-5 / o-series models).",
    )
    stream: bool = Field(
        default=False,
        description="Optional. Defaults to `false` (standard JSON response). When `true`, streams Server-Sent Events (`text/event-stream`) ending with `data: [DONE]`.",
    )
    tools: list[dict[str, Any]] | None = Field(
        default=None,
        description="Optional. OpenAI-compatible function/tool definitions.",
    )
    tool_choice: str | dict[str, Any] | None = Field(
        default=None,
        description="Optional. Controls tool selection (`\"auto\"`, `\"none\"`, or a specific tool object).",
    )
    top_p: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Optional. Nucleus sampling probability mass.",
    )
    stop: str | list[str] | None = Field(
        default=None,
        description="Optional. Stop sequence string or list of sequences.",
    )
    prompt: PromptReference | None = Field(
        default=None,
        description="Optional. Prompt Registry reference (not required for ordinary chat requests).",
    )


class FunctionCallPayload(BaseModel):
    name: str
    arguments: str


class ToolCallPayload(BaseModel):
    id: str
    type: Literal["function"] = "function"
    function: FunctionCallPayload


class ChoiceMessage(BaseModel):
    role: Literal["assistant"] = "assistant"
    content: str | None = None
    tool_calls: list[ToolCallPayload] | None = None


class ChatCompletionChoice(BaseModel):
    index: int = 0
    message: ChoiceMessage
    finish_reason: str | None = None


class UsageInfo(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class ChatCompletionResponse(BaseModel):
    id: str
    object: Literal["chat.completion"] = "chat.completion"
    created: int
    model: str
    choices: list[ChatCompletionChoice]
    usage: UsageInfo | None = None


class ErrorDetail(BaseModel):
    message: str
    type: str
    code: str | None = None


class ErrorResponse(BaseModel):
    error: ErrorDetail
