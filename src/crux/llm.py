"""Venice AI / LiteLLM OpenAI-compatible client with Gate V6.1 daily USD budget & doom-loop controls."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from .security.doom_loop import DoomLoopBreaker
from .storage.factory import CruxStore, get_store


class BudgetExceededError(RuntimeError):
    """Raised fail-closed before an LLM call when daily USD budget cap is exhausted (Gate V6.1)."""


@dataclass(frozen=True)
class LLMResponse:
    model: str
    content: str
    prompt_tokens: int
    completion_tokens: int
    estimated_cost_usd: float = 0.0


def load_local_env(env_path: Path | str = Path(".env")) -> None:
    """Load key=value pairs from local .env into process env without overwriting explicit env vars."""
    p = Path(env_path)
    if not p.exists():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


def estimate_llm_cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Conservative per-million token USD estimate supporting Venice DeepSeek/GLM and LiteLLM models."""
    lower = model.lower()
    if "glm" in lower:
        in_rate, out_rate = 0.165, 0.55
    elif "deepseek" in lower:
        in_rate, out_rate = 0.33, 1.32
    elif "claude" in lower or "sonnet" in lower:
        in_rate, out_rate = 3.00, 15.00
    elif "gpt-4o" in lower:
        in_rate, out_rate = 2.50, 10.00
    else:
        in_rate, out_rate = 0.50, 1.50
    return round((prompt_tokens * in_rate + completion_tokens * out_rate) / 1_000_000.0, 6)


async def chat_completion(
    *,
    system_prompt: str,
    user_prompt: str,
    model: str | None = None,
    temperature: float = 0.1,
    max_tokens: int = 1200,
    use_litellm_gateway: bool | None = None,
    breaker: DoomLoopBreaker | None = None,
    budget_db_path: Path | str | None = None,
) -> LLMResponse:
    """Execute a chat completion via Venice AI or external LiteLLM Gateway with hard daily budget cap."""
    load_local_env()

    if use_litellm_gateway is None:
        use_litellm_gateway = os.getenv("CRUX_USE_LITELLM_GATEWAY", "").strip() == "1"

    daily_cap = float(os.getenv("CRUX_DAILY_BUDGET_USD", "10.0"))
    db_file = Path(budget_db_path) if budget_db_path is not None else Path(os.getenv("CRUX_BUDGET_DB_PATH", ".crux-runtime/crux.db"))
    budget_store: CruxStore | None = None
    if os.getenv("CRUX_DISABLE_BUDGET_LEDGER", "").strip() != "1":
        # Honor explicit budget_db_path file override on SQLite instead of routing to shared Postgres (#24)
        budget_store = get_store(db_file, database_url="" if budget_db_path is not None else None)

    if use_litellm_gateway:
        base_url = os.getenv("LITELLM_BASE_URL", "http://127.0.0.1:4000").rstrip("/") + "/v1"
        api_key = os.getenv("LITELLM_VIRTUAL_KEY") or os.getenv("LITELLM_MASTER_KEY", "")
        chosen_model = model or "auditor-synthesis"
    else:
        base_url = os.getenv("VENICE_BASE_URL", "https://api.venice.ai/api/v1").rstrip("/")
        api_key = os.getenv("VENICE_API_KEY", "")
        chosen_model = model or os.getenv("VENICE_DEFAULT_MODEL", "deepseek-v4-1-flash-uncensored")

    # Atomically reserve conservative projected cost BEFORE dispatching HTTP request so concurrent
    # asyncio.gather() benches cannot race past the daily USD cap.
    reserved_day: str | None = None
    reserved_usd: float = 0.0
    if budget_store is not None:
        projected_prompt_toks = max(1, (len(system_prompt) + len(user_prompt)) // 4)
        projected_usd = estimate_llm_cost_usd(chosen_model, projected_prompt_toks, max(1, int(max_tokens)))
        try:
            reserved_day, reserved_usd = await asyncio.to_thread(
                budget_store.reserve_llm_budget,
                projected_cost_usd=projected_usd,
                hard_cap_usd=daily_cap,
            )
        except PermissionError as exc:
            raise BudgetExceededError(str(exc)) from exc

    if not api_key:
        if budget_store is not None and reserved_day is not None:
            await asyncio.to_thread(
                budget_store.reconcile_llm_budget,
                day_utc=reserved_day,
                reserved_cost_usd=reserved_usd,
                actual_cost_usd=0.0,
                hard_cap_usd=daily_cap,
                count_call=False,
            )
        raise RuntimeError("Missing VENICE_API_KEY (or LITELLM key) in environment / .env")

    if breaker is not None:
        try:
            breaker.record_call(
                "llm_chat",
                {"model": chosen_model, "prompt_len": len(user_prompt), "prompt_head": user_prompt[:120]},
            )
        except Exception:
            if budget_store is not None and reserved_day is not None:
                await asyncio.to_thread(
                    budget_store.reconcile_llm_budget,
                    day_utc=reserved_day,
                    reserved_cost_usd=reserved_usd,
                    actual_cost_usd=0.0,
                    hard_cap_usd=daily_cap,
                    count_call=False,
                )
            raise

    payload: dict[str, Any] = {
        "model": chosen_model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if "api.venice.ai" in base_url:
        payload["venice_parameters"] = {"include_venice_system_prompt": False}

    try:
        async with httpx.AsyncClient(follow_redirects=False, timeout=90.0) as client:
            resp = await client.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()
    except Exception:
        if budget_store is not None and reserved_day is not None:
            try:
                await asyncio.to_thread(
                    budget_store.reconcile_llm_budget,
                    day_utc=reserved_day,
                    reserved_cost_usd=reserved_usd,
                    actual_cost_usd=0.0,
                    hard_cap_usd=daily_cap,
                    count_call=False,
                )
            except Exception:
                pass
        raise

    choice = data["choices"][0]["message"]["content"] or ""
    usage = data.get("usage") or {}
    p_toks = int(usage.get("prompt_tokens") or 0)
    c_toks = int(usage.get("completion_tokens") or 0)
    # Conservative fallback token estimate when provider omits `usage` so budget caps cannot be bypassed
    if p_toks == 0 and (system_prompt or user_prompt):
        p_toks = max(1, (len(system_prompt) + len(user_prompt)) // 4)
    if c_toks == 0 and choice:
        c_toks = max(1, len(choice) // 4)
    used_model = str(data.get("model", chosen_model))
    est_cost = estimate_llm_cost_usd(used_model, p_toks, c_toks)
    if budget_store is not None and reserved_day is not None:
        try:
            await asyncio.to_thread(
                budget_store.reconcile_llm_budget,
                day_utc=reserved_day,
                reserved_cost_usd=reserved_usd,
                prompt_tokens=p_toks,
                completion_tokens=c_toks,
                actual_cost_usd=est_cost,
                hard_cap_usd=daily_cap,
                count_call=True,
            )
        except Exception:
            # Do not mask a completed provider response if local SQLite accounting transiently fails
            pass

    return LLMResponse(
        model=used_model,
        content=choice.strip(),
        prompt_tokens=p_toks,
        completion_tokens=c_toks,
        estimated_cost_usd=est_cost,
    )
