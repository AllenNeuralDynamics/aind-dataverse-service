"""Test routes"""

import asyncio
import json
import time
from datetime import datetime
from typing import List
from unittest.mock import MagicMock, patch

import pytest
from allen_powerplatform_client.exceptions import NotFoundException
from azure.core.credentials import AccessToken
from azure.identity import ClientSecretCredential
from fastapi_cache.key_builder import default_key_builder
from PowerPlatform.Dataverse.models import Record
from starlette.testclient import TestClient

from aind_dataverse_service_server.route import (
    MultiPageResultError,
    _fetch_single_page,
    get_access_token,
    get_dataverse_access_token,
    get_funding_data,
    get_histology_data,
    get_imaging_data,
    get_water_restriction_data,
    key_builder_without_credential,
)
from tests.conftest import RESOURCES_DIR


class TestKeyBuilderWithoutCredential:
    """Tests key_builder_without_credential"""

    @staticmethod
    def key(func, *args, **kwargs) -> str:
        """Key for a call of func"""
        return key_builder_without_credential(
            func, "fastapi-cache:", args=args, kwargs=kwargs
        )

    @staticmethod
    def default_key(func, *args, **kwargs) -> str:
        """Key the default key builder gives a call of func"""
        return default_key_builder(
            func, "fastapi-cache:", args=args, kwargs=kwargs
        )

    def test_ignores_credential(self):
        """Tests different credentials, positional or keyword, give the key
        the call had before the function took a credential"""
        first = ClientSecretCredential("tenant-id", "client-id", "secret")
        second = ClientSecretCredential("tenant-id", "client-id", "secret")
        assert self.default_key(get_funding_data) == self.key(
            get_funding_data, first
        )
        assert self.default_key(
            get_water_restriction_data, mouse_id="858802"
        ) == self.key(
            get_water_restriction_data, mouse_id="858802", credential=second
        )

    def test_keeps_other_arguments(self):
        """Tests arguments other than the credential still change the key"""
        credential = ClientSecretCredential("tenant-id", "client-id", "secret")
        assert self.key(
            get_histology_data,
            subject_id="782745",
            start_date_gte=None,
            end_date_lte=None,
            credential=credential,
        ) != self.key(
            get_histology_data,
            subject_id="886598",
            start_date_gte=None,
            end_date_lte=None,
            credential=credential,
        )


class TestRoute:
    """Test Routes."""

    def test_get_health(self, client: TestClient):
        """Tests a good response"""
        response = client.get("/healthcheck")
        assert 200 == response.status_code
        assert "OK" == response.json()["status"]

    async def test_get_access_token_concurrent_calls(self):
        """Tests concurrent token requests, for both scopes, get tokens from
        the credential one at a time, so a new token is only requested
        once"""
        in_flight = []
        overlapped = []

        def get_token(*args):
            """Record whether another get_token call was running"""
            overlapped.append(bool(in_flight))
            in_flight.append(1)
            time.sleep(0.001)
            in_flight.pop()
            return AccessToken(token="abc", expires_on=100)

        credential = MagicMock()
        credential.get_token.side_effect = get_token
        results = await asyncio.gather(
            *[get_access_token(credential) for _ in range(16)],
            *[get_dataverse_access_token(credential) for _ in range(16)],
        )
        assert ["abc"] * 16 == results[:16]
        assert all(r["token"] == "abc" for r in results[16:])
        assert 32 == credential.get_token.call_count
        assert not any(overlapped)

    async def test_get_access_token_runs_off_event_loop(self):
        """Tests the blocking token request runs in a worker thread, not
        on the event loop"""
        running_loops = []

        def get_token(*args):
            """Record the event loop running in this thread, if any"""
            try:
                running_loops.append(asyncio.get_running_loop())
            except RuntimeError:
                running_loops.append(None)
            return AccessToken(token="abc", expires_on=100)

        credential = MagicMock()
        credential.get_token.side_effect = get_token
        assert "abc" == await get_access_token(credential)
        assert [None] == running_loops

    async def test_get_access_token(self):
        """Tests get_access_token requests the Power Automate scope from the
        credential"""
        credential = MagicMock()
        credential.get_token.return_value = AccessToken(
            token="abc", expires_on=100
        )
        token = await get_access_token(credential)
        credential.get_token.assert_called_once_with(
            "https://service.flow.microsoft.com//.default"
        )
        assert "abc" == token

    async def test_get_dataverse_access_token_runs_off_event_loop(self):
        """Tests the blocking token request runs in a worker thread, not
        on the event loop"""
        running_loops = []

        def get_token(*args):
            """Record the event loop running in this thread, if any"""
            try:
                running_loops.append(asyncio.get_running_loop())
            except RuntimeError:
                running_loops.append(None)
            return AccessToken(token="abc", expires_on=100)

        credential = MagicMock()
        credential.get_token.side_effect = get_token
        assert "abc" == (await get_dataverse_access_token(credential))["token"]
        assert [None] == running_loops

    async def test_get_dataverse_access_token(self):
        """Tests get_dataverse_access_token requests the default Dataverse
        scope from the credential"""
        credential = MagicMock()
        credential.get_token.return_value = AccessToken(
            token="abc", expires_on=100
        )
        access_token = await get_dataverse_access_token(credential)
        credential.get_token.assert_called_once_with(
            "http://example.com/.default"
        )
        assert {"token": "abc", "expires_on": 100} == access_token

    async def test_get_dataverse_access_token_with_scope(self):
        """Tests get_dataverse_access_token requests the given scope"""
        credential = MagicMock()
        credential.get_token.return_value = AccessToken(
            token="abc", expires_on=100
        )
        await get_dataverse_access_token(
            credential, scope_url="http://new.example.com/.default"
        )
        credential.get_token.assert_called_once_with(
            "http://new.example.com/.default"
        )

    @patch(
        "aind_dataverse_service_server.route."
        "allen_powerplatform_client.DefaultApi"
    )
    @patch(
        "aind_dataverse_service_server.route."
        "allen_powerplatform_client.ApiClient"
    )
    @patch("aind_dataverse_service_server.route.get_access_token")
    def test_get_table_data_200_response(
        self,
        mock_get_token: MagicMock,
        mock_api_client: MagicMock,
        mock_default_api: MagicMock,
        client: TestClient,
        mock_table_data,
    ):
        """Tests a successful table data retrieval"""

        mock_get_token.return_value = "mock_token"
        mock_instance = MagicMock()
        mock_instance.get_table_data.return_value = mock_table_data
        mock_default_api.return_value = mock_instance
        mock_api_client.return_value.__enter__.return_value = MagicMock()

        response = client.get("/tables/cr138_projects")
        assert 200 == response.status_code
        assert isinstance(response.json(), list)
        assert len(response.json()) == 2
        mock_get_token.assert_awaited_once_with(client.app.state.credential)

    @patch(
        "aind_dataverse_service_server.route."
        "allen_powerplatform_client.DefaultApi"
    )
    @patch(
        "aind_dataverse_service_server.route."
        "allen_powerplatform_client.ApiClient"
    )
    @patch("aind_dataverse_service_server.route.get_access_token")
    def test_get_table_data_exception_response(
        self,
        mock_get_token: MagicMock,
        mock_api_client: MagicMock,
        mock_default_api: MagicMock,
        client: TestClient,
        mock_table_data,
    ):
        """Tests error is properly handled during table data retrieval"""

        mock_get_token.return_value = "mock_token"
        mock_instance = MagicMock()

        # Create a proper NotFoundException instance with required attributes
        mock_http_resp = MagicMock()
        mock_http_resp.status = 404
        mock_http_resp.reason = "Not Found"
        not_found_exception = NotFoundException(
            http_resp=mock_http_resp,
            body="",
            data=None,
        )
        not_found_exception.status = 404
        not_found_exception.reason = "Not Found"

        mock_instance.get_table_data.side_effect = not_found_exception
        mock_default_api.return_value = mock_instance
        mock_api_client.return_value.__enter__.return_value = MagicMock()

        response = client.get("/tables/non_existent_table")
        assert 404 == response.status_code
        assert "Error fetching non_existent_table" in response.json()["detail"]

    @patch(
        "aind_dataverse_service_server.route."
        "allen_powerplatform_client.DefaultApi"
    )
    @patch(
        "aind_dataverse_service_server.route."
        "allen_powerplatform_client.ApiClient"
    )
    @patch("aind_dataverse_service_server.route.get_access_token")
    def test_get_table_info_200_response(
        self,
        mock_get_token: MagicMock,
        mock_api_client: MagicMock,
        mock_default_api: MagicMock,
        client: TestClient,
        mock_entity_table_rows,
    ):
        """Tests a successful table info retrieval"""

        mock_get_token.return_value = "mock_token"
        mock_instance = MagicMock()
        mock_instance.get_table_names.return_value = mock_entity_table_rows
        mock_default_api.return_value = mock_instance
        mock_api_client.return_value.__enter__.return_value = MagicMock()

        response = client.get("/tables")
        assert 200 == response.status_code
        assert isinstance(response.json(), list)
        assert len(response.json()) == 3
        assert response.json()[0]["entitysetname"] == "cr138_projects"
        mock_get_token.assert_awaited_once_with(client.app.state.credential)

    @patch(
        "aind_dataverse_service_server.route."
        "allen_powerplatform_client.DefaultApi"
    )
    @patch(
        "aind_dataverse_service_server.route."
        "allen_powerplatform_client.ApiClient"
    )
    @patch("aind_dataverse_service_server.route.get_access_token")
    def test_get_table_info_empty_response(
        self,
        mock_get_token: MagicMock,
        mock_api_client: MagicMock,
        mock_default_api: MagicMock,
        client: TestClient,
        mock_entity_table_rows,
    ):
        """Tests a successful table info retrieval with empty response"""

        mock_get_token.return_value = "mock_token"
        mock_instance = MagicMock()
        mock_instance.get_table_names.return_value = None
        mock_default_api.return_value = mock_instance
        mock_api_client.return_value.__enter__.return_value = MagicMock()

        response = client.get("/tables")
        assert 200 == response.status_code
        assert isinstance(response.json(), list)
        assert len(response.json()) == 0

    @patch(
        "aind_dataverse_service_server.route."
        "allen_powerplatform_client.DefaultApi"
    )
    @patch(
        "aind_dataverse_service_server.route."
        "allen_powerplatform_client.ApiClient"
    )
    @patch("aind_dataverse_service_server.route.get_access_token")
    def test_get_table_info_exception_response(
        self,
        mock_get_token: MagicMock,
        mock_api_client: MagicMock,
        mock_default_api: MagicMock,
        client: TestClient,
    ):
        """Tests error is properly handled during table info retrieval"""

        mock_get_token.return_value = "mock_token"
        mock_instance = MagicMock()

        mock_http_resp = MagicMock()
        mock_http_resp.status = 404
        mock_http_resp.reason = "Not Found"
        not_found_exception = NotFoundException(
            http_resp=mock_http_resp,
            body="",
            data=None,
        )
        not_found_exception.status = 404
        not_found_exception.reason = "Not Found"

        mock_instance.get_table_names.side_effect = not_found_exception
        mock_default_api.return_value = mock_instance
        mock_api_client.return_value.__enter__.return_value = MagicMock()

        response = client.get("/tables")
        assert 404 == response.status_code
        assert "Error fetching table info" in response.json()["detail"]

    @patch(
        "aind_dataverse_service_server.route."
        "allen_powerplatform_client.DefaultApi"
    )
    @patch(
        "aind_dataverse_service_server.route."
        "allen_powerplatform_client.ApiClient"
    )
    @patch("aind_dataverse_service_server.route.get_access_token")
    def test_table_requests_run_off_event_loop(
        self,
        mock_get_token: MagicMock,
        mock_api_client: MagicMock,
        mock_default_api: MagicMock,
        client: TestClient,
        mock_table_data,
        mock_entity_table_rows,
    ):
        """Tests the blocking table requests run in a worker thread, not on
        the event loop"""
        running_loops = []

        def record_loop(return_value):
            """Return a side effect that records the event loop running in
            its thread, if any"""

            def side_effect(*args, **kwargs):
                """Record the running loop and return the value"""
                try:
                    running_loops.append(asyncio.get_running_loop())
                except RuntimeError:
                    running_loops.append(None)
                return return_value

            return side_effect

        mock_get_token.return_value = "mock_token"
        mock_instance = MagicMock()
        mock_instance.get_table_data.side_effect = record_loop(mock_table_data)
        mock_instance.get_table_names.side_effect = record_loop(
            mock_entity_table_rows
        )
        mock_default_api.return_value = mock_instance
        mock_api_client.return_value.__enter__.return_value = MagicMock()

        assert 200 == client.get("/tables/cr138_projects").status_code
        assert 200 == client.get("/tables").status_code
        assert [None, None] == running_loops

    @patch(
        "aind_dataverse_service_server.route."
        "allen_powerplatform_client.DefaultApi"
    )
    @patch(
        "aind_dataverse_service_server.route."
        "allen_powerplatform_client.ApiClient"
    )
    @patch("aind_dataverse_service_server.route.get_access_token")
    def test_get_table_data_with_query_params(
        self,
        mock_get_token: MagicMock,
        mock_api_client: MagicMock,
        mock_default_api: MagicMock,
        client: TestClient,
        mock_table_data,
    ):
        """Tests table data retrieval with all optional query parameters"""
        mock_get_token.return_value = "mock_token"
        mock_instance = MagicMock()
        mock_instance.get_table_data.return_value = mock_table_data
        mock_default_api.return_value = mock_instance
        mock_api_client.return_value.__enter__.return_value = MagicMock()

        params = {
            "columns": "name,createdon",
            "filter": "status eq 'Active'",
        }
        response = client.get("/tables/cr138_projects", params=params)
        assert response.status_code == 200
        assert isinstance(response.json(), list)
        assert len(response.json()) == 2

    @patch("aind_dataverse_service_server.route.DataverseClient")
    async def test_get_funding_data(
        self,
        mock_dataverse_client: MagicMock,
        client: TestClient,
        mock_funding_records,
    ):
        """Tests get_funding_data method"""
        credential = MagicMock()
        mock_instance = (
            mock_dataverse_client.return_value.__enter__.return_value
        )
        mock_instance.query.sql.return_value = mock_funding_records
        response = await get_funding_data(credential=credential)
        assert [r.data for r in mock_funding_records] == response

    @patch("aind_dataverse_service_server.route.DataverseClient")
    async def test_get_water_restriction_data(
        self,
        mock_dataverse_client: MagicMock,
        client: TestClient,
        mock_water_restriction_records,
    ):
        """Tests get_water_restriction_data method"""
        credential = MagicMock()
        mock_instance = (
            mock_dataverse_client.return_value.__enter__.return_value
        )
        mock_instance.query.sql.return_value = mock_water_restriction_records
        response = await get_water_restriction_data(
            mouse_id="858802", credential=credential
        )
        assert [r.data for r in mock_water_restriction_records] == response

    @patch("aind_dataverse_service_server.route.get_funding_data")
    async def test_get_funding_200(
        self,
        mock_get_funding_data: MagicMock,
        client: TestClient,
        mock_funding_records: List[Record],
    ):
        """Tests a good response when fetching funding info"""
        mock_get_funding_data.return_value = [
            r.data for r in mock_funding_records
        ]

        response = client.get("/funding")
        expected_response = [
            {
                "project_name": "Magnetogenetic control of AD cell types",
                "subproject": "Subproject 1",
                "project_code": "127-01-006-20",
                "funding_institution": "National Institutes of Health",
                "grant_number": "R61AG094651",
                "fundees": "Person One",
                "investigators": "Person Two",
            },
            {
                "project_name": "BHA Precision Medicine Program",
                "subproject": None,
                "project_code": "127-01-004-10",
                "funding_institution": "Allen Institute",
                "grant_number": None,
                "fundees": None,
                "investigators": None,
            },
        ]
        assert 200 == response.status_code
        assert expected_response == response.json()
        mock_get_funding_data.assert_awaited_once_with(
            credential=client.app.state.credential
        )

    @patch("aind_dataverse_service_server.route.get_water_restriction_data")
    async def test_get_water_restriction_200(
        self,
        mock_get_water_restriction_data: MagicMock,
        client: TestClient,
        mock_water_restriction_records: List[Record],
    ):
        """Tests a good response when fetching water restriction info"""
        mock_get_water_restriction_data.return_value = [
            r.data for r in mock_water_restriction_records
        ]
        response = client.get(
            "/water_restriction", params={"mouse_id": "858802"}
        )
        mock_get_water_restriction_data.assert_awaited_once_with(
            mouse_id="858802", credential=client.app.state.credential
        )
        expected_response = [
            {
                "mouse_id": "858802",
                "protocol_id": None,
                "record_name": "858802_20260806T232937Z",
                "active_record": True,
                "baseline_weight": "30.67",
                "last_watered_datetime": "2026-08-13T23:31:52Z",
                "low_weight_threshold": "22.57",
                "target_weight": "26.07",
                "targeted_weight_percentage": "0.85",
                "water_restriction_status": "252080002",
                "change_date_time": "2026-08-12T22:08:28Z",
                "new_value": "active water restriction",
                "old_value": "adlib: baseline weight establishment",
            },
            {
                "mouse_id": "858802",
                "protocol_id": None,
                "record_name": "858802_20260806T232937Z",
                "active_record": True,
                "baseline_weight": "30.67",
                "last_watered_datetime": "2026-08-13T23:31:52Z",
                "low_weight_threshold": "22.57",
                "target_weight": "26.07",
                "targeted_weight_percentage": "0.85",
                "water_restriction_status": "252080002",
                "change_date_time": "2026-08-13T23:32:30Z",
                "new_value": "adlib: paused water restriction",
                "old_value": "active water restriction",
            },
        ]
        assert 200 == response.status_code
        assert expected_response == response.json()

    def test_fetch_single_page_rejects_multiple_pages(
        self, mock_delipidation_records: List[Record]
    ):
        """Tests a result that needs a second page is refused, not returned
        incomplete."""
        mock_client = MagicMock()
        mock_client.query.fetchxml.return_value.execute_pages.return_value = [
            mock_delipidation_records[:1],
            mock_delipidation_records[1:],
        ]
        with pytest.raises(MultiPageResultError):
            _fetch_single_page(mock_client, "<fetch />")

    def test_fetch_single_page_no_pages(self):
        """Tests a query that returns no pages gives no rows."""
        mock_client = MagicMock()
        mock_client.query.fetchxml.return_value.execute_pages.return_value = []
        assert [] == _fetch_single_page(mock_client, "<fetch />")

    @patch("aind_dataverse_service_server.route.DataverseClient")
    async def test_get_histology_data(
        self,
        mock_dataverse_client: MagicMock,
        mock_delipidation_records: List[Record],
    ):
        """Tests get_histology_data runs the delipidation query against the
        new environment"""
        credential = MagicMock()
        credential.get_token.return_value = AccessToken(
            token="abc", expires_on=100
        )
        mock_instance = (
            mock_dataverse_client.return_value.__enter__.return_value
        )
        mock_pages = mock_instance.query.fetchxml.return_value.execute_pages
        mock_pages.return_value = [mock_delipidation_records]
        response = await get_histology_data(
            subject_id="782745",
            start_date_gte=None,
            end_date_lte=None,
            credential=credential,
        )
        assert [r.data for r in mock_delipidation_records] == response
        assert 1 == mock_instance.query.fetchxml.call_count
        assert (
            "http://new.example.com"
            == mock_dataverse_client.call_args.kwargs["base_url"]
        )
        credential.get_token.assert_called_once_with(
            "http://new.example.com/.default"
        )

    @patch("aind_dataverse_service_server.route.get_histology_data")
    async def test_get_histology_200(
        self,
        mock_get_histology_data: MagicMock,
        client: TestClient,
        mock_delipidation_records: List[Record],
    ):
        """Tests a good response when fetching histology info"""
        mock_get_histology_data.return_value = [
            r.data for r in mock_delipidation_records
        ]
        response = client.get(
            "/histology",
            params={"subject_id": "782745", "start_date_gte": "2026-09-01"},
        )
        assert 200 == response.status_code
        body = response.json()
        assert [
            "SmartSPIM Delipidation",
            "SmartSPIM Refractive Index Matching",
            "SmartSPIM Delipidation",
        ] == [r["procedure_name"] for r in body]
        assert {
            "procedure_name": "SmartSPIM Delipidation",
            "experiment_run_created_on": "2026-09-16T21:20:51Z",
            "specimen_id": "782745",
            "subject_id": "782745",
            "protocol_id": None,
            "protocol_name": None,
            "washes": [
                {
                    "wash_name": "Active Delipidation",
                    "wash_type": "Active Delipidation",
                    "start_time": "2026-09-16T22:23:00Z",
                    "end_time": "2026-09-16T22:24:00Z",
                    "modified_by": "Person One",
                    "notes": "Extended by one day",
                    "reagents": [
                        {
                            "name": "Conduction Buffer",
                            "source": None,
                            "lot_number": "K08S108",
                        },
                        {
                            "name": "Delipidation Buffer",
                            "source": None,
                            "lot_number": "DBBP0825",
                        },
                    ],
                }
            ],
        } == body[0]
        kwargs = mock_get_histology_data.call_args.kwargs
        assert client.app.state.credential is kwargs["credential"]
        assert ("782745", datetime(2026, 9, 1), None) == (
            kwargs["subject_id"],
            kwargs["start_date_gte"],
            kwargs["end_date_lte"],
        )

    @pytest.mark.parametrize("params", [{}, {"subject_id": ""}])
    def test_get_histology_missing_subject_422(
        self, client: TestClient, params: dict
    ):
        """Tests a missing or empty subject_id is rejected"""
        response = client.get("/histology", params=params)
        assert 422 == response.status_code

    @patch("aind_dataverse_service_server.route.DataverseClient")
    async def test_get_imaging_data(
        self,
        mock_dataverse_client: MagicMock,
    ):
        """Tests get_imaging_data runs the imaging query against the new
        environment"""
        credential = MagicMock()
        credential.get_token.return_value = AccessToken(
            token="abc", expires_on=100
        )
        mock_instance = (
            mock_dataverse_client.return_value.__enter__.return_value
        )
        record = Record(id="", table="", data={"subject_id": "886598"})
        mock_pages = mock_instance.query.fetchxml.return_value.execute_pages
        mock_pages.return_value = [[record]]
        response = await get_imaging_data(
            subject_id="886598",
            start_date_gte=None,
            end_date_lte=None,
            credential=credential,
        )
        assert [{"subject_id": "886598"}] == response
        assert "aibs_wholebrainimaging" in (
            mock_instance.query.fetchxml.call_args.args[0]
        )
        assert (
            "http://new.example.com"
            == mock_dataverse_client.call_args.kwargs["base_url"]
        )

    @patch("aind_dataverse_service_server.route.get_imaging_data")
    async def test_get_smartspim_imaging_200(
        self, mock_get_imaging_data: MagicMock, client: TestClient
    ):
        """Tests a good response when fetching SmartSPIM imaging info"""
        with open(RESOURCES_DIR / "imaging_886598.json") as f:
            mock_get_imaging_data.return_value = json.load(f)
        response = client.get(
            "/smartspim_imaging",
            params={"subject_id": "886598", "end_date_lte": "2026-10-01"},
        )
        assert 200 == response.status_code
        assert [
            {
                "experiment_run_created_on": "2026-09-17T21:31:42Z",
                "order_created_by": "Person 2",
                "order_project_id": (
                    "Thalamus - Project 1 Mesoscale thalamic circuits"
                ),
                "specimen_id": "886598",
                "subject_id": "886598",
                "protocol_name": None,
                "protocol_id": None,
                "date_performed": "2026-10-13T00:00:00Z",
                "chamber_immersion_medium": "Cargille oil",
                "sample_immersion_medium": "EasyIndex",
                "chamber_refractive_index": "1.52",
                "sample_refractive_index": "1.52",
                "instrument_id": None,
                "instrument_nickname": "Heffer",
                "experimenter_name": "Person 1",
                "z_direction": "Superior_to_inferior",
                "y_direction": "Anterior_to_posterior",
                "x_direction": "Left_to_right",
                "imaging_channels": ["488", "639"],
                "stitching_channels": "488",
                "ccf_registration_channels": "639",
                "cell_segmentation_channels": None,
            }
        ] == response.json()
        kwargs = mock_get_imaging_data.call_args.kwargs
        assert client.app.state.credential is kwargs["credential"]
        assert ("886598", None, datetime(2026, 10, 1)) == (
            kwargs["subject_id"],
            kwargs["start_date_gte"],
            kwargs["end_date_lte"],
        )

    @pytest.mark.parametrize("params", [{}, {"subject_id": ""}])
    def test_get_smartspim_imaging_missing_subject_422(
        self, client: TestClient, params: dict
    ):
        """Tests a missing or empty subject_id is rejected"""
        response = client.get("/smartspim_imaging", params=params)
        assert 422 == response.status_code


if __name__ == "__main__":
    pytest.main([__file__])
