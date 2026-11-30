"""Module to test main app"""

from unittest.mock import MagicMock, patch

import pytest
from redis.asyncio.retry import Retry
from redis.exceptions import ConnectionError, TimeoutError
from starlette.testclient import TestClient


class TestMain:
    """Tests app endpoints"""

    def test_get_healthcheck(self, client: TestClient):
        """Tests healthcheck"""
        response = client.get("/healthcheck")
        assert 200 == response.status_code

    def test_app_with_redis(self, client_with_redis: TestClient):
        """Tests client is instantiated correctly when redis_url set."""
        from aind_dataverse_service_server import main

        response = client_with_redis.get("/healthcheck")
        assert 200 == response.status_code
        kwargs = main.from_url.call_args.kwargs
        assert kwargs["socket_timeout"] == 5
        assert kwargs["socket_connect_timeout"] == 5
        assert kwargs["health_check_interval"] == 30
        assert isinstance(kwargs["retry"], Retry)
        assert kwargs["retry_on_error"] == [ConnectionError, TimeoutError]

    @patch("aind_dataverse_service_server.main.ClientSecretCredential")
    def test_app_shares_credential(self, mock_credential: MagicMock):
        """Tests the shared Azure credential is created from the settings at
        startup and closed on shutdown."""
        from aind_dataverse_service_server.main import app

        with TestClient(app):
            assert mock_credential.return_value is app.state.credential
            mock_credential.assert_called_once_with(
                tenant_id="example-tenant-id",
                client_id="example_client_id",
                client_secret="example_client_secret",
            )
            mock_credential.return_value.close.assert_not_called()
        mock_credential.return_value.close.assert_called_once()

    def test_app_with_in_memory_cache(self, client: TestClient):
        """Tests client is instantiated correctly when redis_url None."""
        response = client.get("/healthcheck")
        assert 200 == response.status_code


if __name__ == "__main__":
    pytest.main([__file__])
