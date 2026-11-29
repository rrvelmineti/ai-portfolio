"""Provider registry: lookup, lazy creation, unknown names, and the failover order the
gateway walks through registered providers."""

from __future__ import annotations

import pytest
from ai_platform_gateway import ProviderUnavailable
from ai_platform_gateway.providers import registry as registry_module
from ai_platform_gateway.providers.registry import ProviderRegistry
from ai_platform_gateway.testing import FakeProvider, GatewayFactory


def test_builtin_names_are_known_without_loading_any_sdk() -> None:
    names = ProviderRegistry().names()
    assert names == sorted(["anthropic", "openai", "azure_openai", "bedrock", "gemini", "groq"])


def test_get_creates_once_and_returns_the_same_instance() -> None:
    made: list[FakeProvider] = []

    def factory() -> FakeProvider:
        made.append(FakeProvider("lazy", ["ok"]))
        return made[-1]

    reg = ProviderRegistry(factories={"lazy": factory})
    assert made == []  # nothing is built until it's asked for
    first = reg.get("lazy")
    assert reg.get("lazy") is first and len(made) == 1


def test_unknown_provider_is_a_key_error_naming_it() -> None:
    reg = ProviderRegistry(factories={})
    with pytest.raises(KeyError, match="unknown provider 'nope'"):
        reg.get("nope")


def test_register_adds_and_replaces() -> None:
    reg = ProviderRegistry(factories={})
    one, two = FakeProvider("x", ["1"]), FakeProvider("x", ["2"])
    reg.register("x", one)
    assert reg.get("x") is one and reg.names() == ["x"]
    reg.register("x", two)  # replaced, including for a later get
    assert reg.get("x") is two and reg.names() == ["x"]


def test_builtin_factory_imports_the_adapter_class_lazily(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(
        registry_module._BUILTIN,  # noqa: SLF001
        "fake",
        ("ai_platform_gateway.testing", "FakeProvider"),
    )
    # the dotted path is only resolved on first use; FakeProvider needs a name, so the
    # factory's no-argument call fails with TypeError rather than ImportError/KeyError
    reg = ProviderRegistry()
    assert "fake" in reg.names()
    with pytest.raises(TypeError):
        reg.get("fake")
    monkeypatch.setitem(registry_module._BUILTIN, "broken", ("no.such.module", "X"))  # noqa: SLF001
    with pytest.raises(ModuleNotFoundError):
        ProviderRegistry().get("broken")


def _down() -> ProviderUnavailable:
    return ProviderUnavailable("down", status_code=503)


def test_failover_walks_the_alias_chain_in_order(make_gateway: GatewayFactory) -> None:
    """``main`` is a/chat, b/chat, c/chat: a and b fail, c answers; later ones stay unused."""
    a = FakeProvider("a", [_down()])
    b = FakeProvider("b", [_down()])
    c = FakeProvider("c", ["ok"])
    res = make_gateway([a, b, c]).complete("hi", "main")
    assert res.text == "c:ok" and res.fallback_used is True
    assert a.requests and b.requests and len(c.requests) == 1
    assert [r.model for r in (a.requests[0], b.requests[0], c.requests[0])] == [
        "a-chat",
        "b-chat",
        "c-chat",
    ]


def test_failover_stops_at_the_first_provider_that_answers(make_gateway: GatewayFactory) -> None:
    a = FakeProvider("a", [_down()])
    b = FakeProvider("b", ["ok"])
    c = FakeProvider("c", ["never"])
    res = make_gateway([a, b, c]).complete("hi", "main")
    assert res.text == "b:ok" and c.requests == []


def test_registration_order_does_not_change_the_failover_order(
    make_gateway: GatewayFactory,
) -> None:
    a, b, c = FakeProvider("a", [_down()]), FakeProvider("b", ["ok"]), FakeProvider("c", ["x"])
    res = make_gateway([c, b, a]).complete("hi", "main")  # registered c, b, a; chain still a, b, c
    assert res.text == "b:ok" and a.requests and len(b.requests) == 1 and c.requests == []
