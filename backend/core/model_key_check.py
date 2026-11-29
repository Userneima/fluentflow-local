"""What a model Key check says, for the settings page and an agent alike.

One place decides it: which providers have a Key check, what a wrong key, an
empty account and an unreachable server each mean in Chinese, and that the
check itself is a model call where it costs one (``model_usage``). The page's
route passes its own request function (tests replace that one); an agent's
route uses the default.

The key is handed in by the caller, which reads it from the credential store:
this module never writes a key and never returns one.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Callable, Optional

import httpx

from backend.core import claude_vision, fake_model, model_usage, text_providers
from backend.core.ai_client import _provider_base_url

TIMEOUT = httpx.Timeout(15.0, connect=8.0)


@dataclass(frozen=True)
class KeyProvider:
    """One provider whose Key can be saved and checked.

    ``write_field`` is where a new Key is saved (the settings page's field);
    ``fields`` are every field that can hold this provider's Key, so deleting
    clears the older spelling too. ``envs`` are the variables read when nothing
    is saved, every spelling this provider is known by; a Key is only accepted
    from one of them (an agent may not point the tool at an unrelated secret).
    """

    id: str
    label: str
    write_field: str
    fields: tuple[str, ...]
    env: str
    envs: tuple[str, ...]


def _text_key_providers() -> dict[str, KeyProvider]:
    return {
        entry.id: KeyProvider(
            id=entry.id,
            label=entry.label,
            write_field=entry.key_write,
            fields=entry.key_settings,
            env=entry.key_envs[0],
            envs=entry.key_envs,
        )
        for entry in text_providers.PROVIDERS.values()
    }


# A key is read from where every other part reads it: this table's field
# first, then its environment variable. Every text provider, plus the
# Anthropic key the visual-note entry uses.
PROVIDERS: dict[str, KeyProvider] = {
    "anthropic": KeyProvider(
        id="anthropic",
        label="Anthropic",
        write_field="anthropic_api_key",
        fields=("anthropic_api_key",),
        env="ANTHROPIC_API_KEY",
        envs=("ANTHROPIC_API_KEY",),
    ),
    **_text_key_providers(),
}

# The caller's request function: the page's route keeps its own so its tests
# can answer instead of reaching a provider. Passing None uses httpx directly.
_http_request: Callable[..., httpx.Response] = httpx.request


def _result(ok: bool, reason: str, message: str) -> dict[str, Any]:
    return {"ok": ok, "reason": reason, "message": message}


def _request(request: Optional[Callable[..., httpx.Response]]) -> Callable[..., httpx.Response]:
    return request or _http_request


def _check_deepseek_key(key: str, request: Callable[..., httpx.Response]) -> dict[str, Any]:
    response = request(
        "GET",
        f"{_provider_base_url('deepseek')}/user/balance",
        headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
        timeout=TIMEOUT,
    )
    if response.status_code == 401:
        return _result(False, "invalid_key", "这个 Key 不对，DeepSeek 不认它。请回到申请页重新复制一遍，注意别多带空格。")
    if response.status_code == 402:
        return _result(False, "no_balance", "Key 是对的，但这个 DeepSeek 账户余额不足。充值后就能写笔记。")
    if response.status_code != 200:
        return _result(False, "provider_error", f"DeepSeek 返回了错误（{response.status_code}），稍后再试。")
    try:
        data = response.json()
    except ValueError:
        data = {}
    if isinstance(data, dict) and data.get("is_available") is False:
        return _result(False, "no_balance", "Key 是对的，但这个 DeepSeek 账户余额不足。充值后就能写笔记。")
    return _result(True, "ok", "Key 可以用。")


def _check_listing_key(
    provider: str, label: str, key: str, request: Callable[..., httpx.Response],
) -> dict[str, Any]:
    response = request(
        "GET", f"{_provider_base_url(provider)}/models",
        headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
        timeout=TIMEOUT,
    )
    if response.status_code in (401, 403):
        return _result(False, "invalid_key", f"这个 Key 不对，{label} 不认它。请回到申请页重新复制一遍，注意别多带空格。")
    if response.status_code != 200:
        return _result(False, "provider_error", f"{label} 返回了错误（{response.status_code}），稍后再试。")
    return _result(True, "ok", "Key 可以用。")


def _check_anthropic_key(key: str, request: Callable[..., httpx.Response]) -> dict[str, Any]:
    base = (os.environ.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com").rstrip("/")
    model = claude_vision.configured_model()
    # One token asked for; it is a call to a model like any other (``model_usage``).
    with model_usage.item("检查 Key"), model_usage.call(model_usage.ANTHROPIC, model) as call:
        if call.fake:
            return _result(True, "fake_model", "假模型开着，没有真的检查这个 Key。")
        response = request(
            "POST",
            f"{base}/v1/messages",
            headers={
                "x-api-key": key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={"model": model, "max_tokens": 1, "messages": [{"role": "user", "content": "hi"}]},
            timeout=TIMEOUT,
        )
        if response.status_code == 200:
            try:
                call.claude_usage((response.json() or {}).get("usage"))
            except (ValueError, AttributeError):
                pass
        else:
            call.refused = f"HTTP {response.status_code}"
    status = response.status_code
    if status == 200:
        return _result(True, "ok", "Key 可以用。")
    try:
        detail = str(((response.json() or {}).get("error") or {}).get("message") or "")
    except (ValueError, AttributeError):
        detail = ""
    if status == 401:
        return _result(False, "invalid_key", "这个 Key 不对，Anthropic 不认它。请回到申请页重新复制一遍，注意别多带空格。")
    if status == 400 and "credit" in detail.lower():
        return _result(False, "no_balance", "Key 是对的，但这个 Anthropic 账户余额不足。充值后就能写笔记。")
    if status == 403:
        return _result(False, "no_permission", f"Key 是对的，但这个账户还不能用写笔记的模型 {model}。")
    if status == 429:
        # The key was accepted; the account is only being slowed down.
        return _result(True, "ok", "Key 可以用（Anthropic 暂时限流，不影响之后写笔记）。")
    return _result(False, "provider_error", f"Anthropic 返回了错误（{status}），稍后再试。")


def check_key(
    provider: str,
    key: str,
    *,
    request: Optional[Callable[..., httpx.Response]] = None,
) -> dict[str, Any]:
    """Whether ``key`` works for ``provider``: ``ok``, ``reason``, ``message``.

    A missing key is ``reason=missing`` and sends nothing. Unknown providers
    raise ``ValueError``; the caller turns that into a 400.
    """
    name = (provider or "").strip().lower()
    entry = PROVIDERS.get(name)
    if entry is None:
        raise ValueError(f"provider must be one of {', '.join(PROVIDERS)}")
    label = entry.label
    value = (key or "").strip()
    if not value:
        return _result(False, "missing", f"还没有保存 {label} 的 Key。")
    send = _request(request)
    try:
        if name != "anthropic" and fake_model.enabled():
            # Free, but still a request to the provider; the fake model sends none.
            return _result(True, "fake_model", "假模型开着，没有真的检查这个 Key。")
        if name == "deepseek":
            return _check_deepseek_key(value, send)
        if name == "anthropic":
            return _check_anthropic_key(value, send)
        return _check_listing_key(name, label, value, send)
    except httpx.TimeoutException:
        return _result(False, "network", f"连 {label} 的服务器超时了，检查一下网络后再试。")
    except httpx.HTTPError:
        return _result(False, "network", f"连不上 {label} 的服务器，检查一下网络后再试。")


__all__ = ["PROVIDERS", "TIMEOUT", "check_key"]
