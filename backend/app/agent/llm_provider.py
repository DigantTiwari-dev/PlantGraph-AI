from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from app.config import settings

logger = logging.getLogger("plantgraph.llm")


class LLMProviderError(RuntimeError):
    """Structured, secret-safe exception for LLM provider failures."""

    def __init__(self, category: str, user_message: str) -> None:
        self.category = category
        self.user_message = user_message
        super().__init__(user_message)


def get_active_provider() -> str:
    configured = (settings.llm_provider or "gemini").strip().lower()
    if configured in ("gemini", "google", "google_genai"):
        return "gemini"
    if configured == "openai":
        return "openai"
    return "gemini"


def redact_secret(text: str, secret: str) -> str:
    cleaned = str(text or "")
    sec = (secret or "").strip()
    if sec and len(sec) >= 4:
        cleaned = cleaned.replace(sec, "[REDACTED]")
    return cleaned


def classify_provider_exception(exc: Exception, *, secret: str = "", provider: str = "gemini") -> LLMProviderError:
    if isinstance(exc, LLMProviderError):
        return exc

    raw_msg = redact_secret(str(exc), secret)
    low = raw_msg.lower()
    code: Optional[int] = getattr(exc, "code", None) or getattr(exc, "status_code", None)

    if (
        code in (401, 403)
        or "api_key_invalid" in low
        or "invalid api key" in low
        or "incorrect api key" in low
        or "permission_denied" in low
        or "unauthorized" in low
        or "authentication" in low
    ):
        return LLMProviderError(
            "invalid_api_key",
            f"{provider.title()} API authentication failed (invalid or unauthorized API key). Check backend .env settings.",
        )

    if code == 429 or "resource_exhausted" in low or "quota" in low or "rate limit" in low or "429" in low:
        return LLMProviderError(
            "quota_exceeded",
            f"{provider.title()} API quota or rate limit exceeded. Wait and retry or check quota limits.",
        )

    if code == 404 or ("not_found" in low and "model" in low) or "model not found" in low or "is not found for api version" in low:
        return LLMProviderError(
            "model_unavailable",
            f"Configured {provider.title()} model is unavailable or unsupported. Check GEMINI_MODEL/OPENAI_MODEL.",
        )

    if any(tok in low for tok in ("timeout", "timed out", "connection", "connecterror", "dns", "network", "name or service not known", "ssl")):
        return LLMProviderError(
            "network_error",
            f"Network error contacting {provider.title()} API: {raw_msg[:140]}",
        )

    if any(tok in low for tok in ("json", "malformed", "empty response", "no candidates", "invalid argument")):
        return LLMProviderError(
            "malformed_response",
            f"{provider.title()} returned an invalid or malformed response.",
        )

    return LLMProviderError(
        "provider_error",
        f"{provider.title()} provider error: {raw_msg[:160]}",
    )


def has_llm_configured() -> bool:
    provider = get_active_provider()
    if provider == "openai":
        return bool(settings.openai_api_key.strip())
    return bool(settings.gemini_api_key.strip())


def _sanitize_json_schema_for_gemini(schema: Dict[str, Any]) -> Dict[str, Any]:
    """Convert Pydantic JSON schema into a clean OpenAPI schema subset accepted by Gemini."""
    if not isinstance(schema, dict):
        return {"type": "OBJECT", "properties": {}}
    props = schema.get("properties") or {}
    clean_props: Dict[str, Any] = {}
    for k, v in props.items():
        if not isinstance(v, dict):
            continue
        p_type = v.get("type")
        if not p_type and "anyOf" in v:
            non_null = [opt for opt in v["anyOf"] if isinstance(opt, dict) and opt.get("type") != "null"]
            if non_null:
                v_copy = dict(non_null[0])
                p_type = v_copy.get("type", "string")
            else:
                p_type = "string"
        entry: Dict[str, Any] = {
            "type": p_type or "string",
            "description": v.get("description") or f"Parameter {k}",
        }
        if entry["type"] == "array":
            items = v.get("items") or {"type": "string"}
            entry["items"] = {"type": items.get("type", "string")} if isinstance(items, dict) else {"type": "string"}
        clean_props[k] = entry

    result: Dict[str, Any] = {"type": "object", "properties": clean_props}
    required = [r for r in (schema.get("required") or []) if r in clean_props]
    if required:
        result["required"] = required
    return result


def build_gemini_tool_declarations(tools: List[Any]) -> types.Tool:
    declarations: List[types.FunctionDeclaration] = []
    for t in tools:
        raw_schema = t.args_schema.model_json_schema() if getattr(t, "args_schema", None) else {"type": "object", "properties": {}}
        clean_schema = _sanitize_json_schema_for_gemini(raw_schema)
        declarations.append(
            types.FunctionDeclaration(
                name=t.name,
                description=(t.description or "").strip()[:1000],
                parameters_json_schema=clean_schema,
            )
        )
    return types.Tool(function_declarations=declarations)


class GeminiLangGraphClient:
    """Official Google Gen AI SDK adapter executing LangGraph Relate tools."""

    def __init__(self, *, api_key: str, model: str, timeout_ms: int = 25000) -> None:
        self.api_key = api_key.strip()
        self.model = (model or "gemini-2.5-flash").strip()
        if not self.api_key:
            raise LLMProviderError("invalid_api_key", "GEMINI_API_KEY is empty.")
        self._client = genai.Client(
            api_key=self.api_key,
            http_options=types.HttpOptions(timeout=timeout_ms),
        )

    def invoke_with_tools(
        self,
        *,
        system_prompt: str,
        history_messages: List[Dict[str, Any]],
        question: str,
        tools: List[Any],
        max_turns: int = 6,
    ) -> str:
        tool_map = {t.name: t for t in tools}

        contents: List[types.Content] = []
        for pm in history_messages[-6:]:
            text = str(pm.get("content") or "").strip()
            if not text:
                continue
            role = "model" if pm.get("role") == "assistant" else "user"
            contents.append(types.Content(role=role, parts=[types.Part.from_text(text=text)]))
        contents.append(types.Content(role="user", parts=[types.Part.from_text(text=question)]))

        cfg_kwargs: Dict[str, Any] = {
            "system_instruction": system_prompt,
            "temperature": 0.0,
        }
        if tools:
            cfg_kwargs["tools"] = [build_gemini_tool_declarations(tools)]
        config = types.GenerateContentConfig(**cfg_kwargs)

        final_text = ""
        for _ in range(max_turns):
            try:
                response = self._client.models.generate_content(
                    model=self.model,
                    contents=contents,
                    config=config,
                )
            except genai_errors.APIError as exc:
                raise classify_provider_exception(exc, secret=self.api_key, provider="gemini") from exc
            except Exception as exc:
                raise classify_provider_exception(exc, secret=self.api_key, provider="gemini") from exc

            candidates = getattr(response, "candidates", None) or []
            if not candidates:
                raise LLMProviderError("malformed_response", "Gemini returned zero response candidates.")

            model_content = getattr(candidates[0], "content", None)
            if model_content is not None:
                contents.append(model_content)

            fn_calls = getattr(response, "function_calls", None) or []
            if fn_calls:
                fn_response_parts: List[types.Part] = []
                for fc in fn_calls:
                    fn_name = getattr(fc, "name", "")
                    fn_args = getattr(fc, "args", None) or {}
                    if not isinstance(fn_args, dict):
                        fn_args = {}
                    tool_fn = tool_map.get(fn_name)
                    if tool_fn is None:
                        output: Any = {"error": f"Unknown tool '{fn_name}'"}
                    else:
                        try:
                            raw_out = tool_fn.invoke(fn_args)
                            try:
                                output = json.loads(raw_out) if isinstance(raw_out, str) else raw_out
                            except Exception:
                                output = {"text": str(raw_out)}
                        except Exception as tool_exc:
                            output = {"error": f"Tool execution error: {tool_exc}"}

                    payload_dict = output if isinstance(output, dict) else {"result": output}
                    fn_response_parts.append(
                        types.Part.from_function_response(
                            name=fn_name,
                            response=payload_dict,
                            id=getattr(fc, "id", None),
                        )
                    )
                contents.append(types.Content(role="user", parts=fn_response_parts))
                continue

            txt = getattr(response, "text", None) or ""
            if not txt and model_content and getattr(model_content, "parts", None):
                txt = "\n".join(str(getattr(p, "text", "") or "") for p in model_content.parts if getattr(p, "text", None))
            final_text = str(txt or "").strip()
            break

        if not final_text:
            raise LLMProviderError("malformed_response", "Gemini returned an empty final response.")
        return final_text
