"""The Kaggle session is reached directly, trusting certifi's roots only.

An IDE agent (Antigravity, 2026-12-07 and 2026-12-08) starts `make api` with
`SSL_CERT_FILE` pointing at its own proxy's CA. Python's default TLS context
reads that variable, so every direct connection to the session failed
verification in 0.05 s, the dashboard said "unreachable", and a freshly
pasted link was never saved. The session URL is a credential, so nothing
inherited from the environment may choose who it is trusted to.
"""

from __future__ import annotations

import http.client
import ssl
from pathlib import Path
from typing import Any
from uuid import UUID

import certifi
import pytest
from pydantic import SecretStr

from packages.llm import kaggle, kaggle_connection, kaggle_setup

FAKE_SESSION = SecretStr("https://kkb-production.jupyter-proxy.kaggle.net/k/1/fake-token/proxy")


def _one_certificate_file(tmp_path: Path) -> Path:
    """A CA file holding one unrelated root, like an agent proxy's certificate."""
    bundle = Path(certifi.where()).read_text()
    end = "-----END CERTIFICATE-----"
    first = bundle[bundle.index("-----BEGIN CERTIFICATE-----") : bundle.index(end) + len(end)]
    path = tmp_path / "proxy_cert.pem"
    path.write_text(first + "\n")
    return path


def _certifi_root_count() -> int:
    return len(ssl.create_default_context(cafile=certifi.where()).get_ca_certs())


@pytest.fixture
def agent_ca_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = _one_certificate_file(tmp_path)
    monkeypatch.setenv("SSL_CERT_FILE", str(path))
    # The failure this guards against: the variable replaces the default roots.
    assert len(ssl.create_default_context().get_ca_certs()) == 1
    return path


class CapturingHTTPS:
    contexts: list[ssl.SSLContext | None] = []

    def __init__(self, host: str, *, timeout: float, context: ssl.SSLContext | None = None) -> None:
        CapturingHTTPS.contexts.append(context)

    def request(self, *args: Any, **kwargs: Any) -> None:
        raise OSError("no network in tests")

    def close(self) -> None:
        return None


@pytest.fixture
def capture_https(monkeypatch: pytest.MonkeyPatch) -> list[ssl.SSLContext | None]:
    CapturingHTTPS.contexts = []
    monkeypatch.setattr(http.client, "HTTPSConnection", CapturingHTTPS)
    return CapturingHTTPS.contexts


def _trusts_certifi_only(context: ssl.SSLContext | None) -> bool:
    return (
        context is not None
        and context.verify_mode == ssl.CERT_REQUIRED
        and context.check_hostname
        and len(context.get_ca_certs()) == _certifi_root_count()
    )


def test_session_trust_ignores_an_inherited_ca_file(agent_ca_file: Path) -> None:
    # Act
    context = kaggle.session_tls()

    # Assert
    assert _trusts_certifi_only(context)


def test_kernel_discovery_uses_session_trust(
    agent_ca_file: Path, capture_https: list[ssl.SSLContext | None]
) -> None:
    # Act
    with pytest.raises(kaggle.ConnectionFailure):
        kaggle_connection.discover_kernels(FAKE_SESSION)

    # Assert
    assert len(capture_https) == 1
    assert _trusts_certifi_only(capture_https[0])


def test_setup_session_calls_use_session_trust(
    agent_ca_file: Path, capture_https: list[ssl.SSLContext | None]
) -> None:
    # Act
    with pytest.raises(kaggle.ConnectionFailure):
        kaggle_setup.Session(FAKE_SESSION)._call("GET")

    # Assert
    assert len(capture_https) == 1
    assert _trusts_certifi_only(capture_https[0])


def test_session_socket_is_direct_and_uses_session_trust(agent_ca_file: Path) -> None:
    # Arrange
    socket_url = kaggle.Connection(server_url=FAKE_SESSION, kernel_id=UUID(int=0)).socket_url()

    # Act: building the connector opens nothing.
    connector = kaggle.SessionConnection(socket_url)

    # Assert
    assert connector.proxy is None
    assert _trusts_certifi_only(connector.create_connection_kwargs["ssl"])
