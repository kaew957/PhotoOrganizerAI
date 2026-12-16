from __future__ import annotations

import platform as host_platform
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest

if host_platform.architecture()[0] == "32bit":
    sys.modules["imagehash"] = ModuleType("imagehash")

import web_app


@pytest.mark.parametrize(
    "environment",
    [
        {},
        {
            "PROCESSOR_ARCHITECTURE": "unknown",
            "PROCESSOR_ARCHITEW6432": "unknown",
        },
    ],
    ids=("missing-architecture-variables", "unknown-architecture-variables"),
)
def test_windows_architecture_falls_back_to_platform_machine(
    monkeypatch: pytest.MonkeyPatch,
    environment: dict[str, str],
) -> None:
    machine = Mock(return_value="AMD64")
    monkeypatch.setattr(web_app, "os", SimpleNamespace(name="nt", environ=environment))
    monkeypatch.setattr(web_app, "platform", SimpleNamespace(machine=machine))

    assert web_app._detect_windows_os_arch() == "64bit"
    machine.assert_called_once_with()


def test_windows_architecture_fallback_detects_32bit_machine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine = Mock(return_value="i386")
    monkeypatch.setattr(
        web_app,
        "os",
        SimpleNamespace(
            name="nt",
            environ={
                "PROCESSOR_ARCHITECTURE": "unknown",
                "PROCESSOR_ARCHITEW6432": "unknown",
            },
        ),
    )
    monkeypatch.setattr(web_app, "platform", SimpleNamespace(machine=machine))

    assert web_app._detect_windows_os_arch() == "32bit"
    machine.assert_called_once_with()
