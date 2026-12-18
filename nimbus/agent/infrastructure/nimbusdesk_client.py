"""HTTP-адаптер прикладного порта NimbusDesk."""

from http import HTTPStatus

import httpx

from nimbus.agent.application.domain_client import DomainFailure, DomainFailureKind, TicketWriteReceipt


class HttpNimbusDeskClient:
    def __init__(self, client: httpx.AsyncClient):
        self._client = client

    async def available(self) -> bool:
        response = await self._client.get("/health", timeout=3)
        return response.is_success

    async def account(self, token: str) -> dict:
        return await self._get("/v1/account", token)

    async def service_status(self, token: str, service_id: str) -> dict:
        return await self._get(f"/v1/status/{service_id}", token)

    async def ticket(self, token: str, ticket_id: str) -> dict:
        return await self._get(f"/v1/tickets/{ticket_id}", token)

    async def _get(self, path: str, token: str) -> dict:
        try:
            response = await self._client.get(path, headers={"Authorization": f"Bearer {token}"})
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            status = e.response.status_code
            if status == HTTPStatus.NOT_FOUND:
                raise DomainFailure(
                    DomainFailureKind.NOT_FOUND_OR_FORBIDDEN,
                    "object not found or not accessible for this user",
                    status,
                ) from e
            if status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
                raise DomainFailure(DomainFailureKind.FORBIDDEN, "access denied", status) from e
            raise DomainFailure(
                DomainFailureKind.DEPENDENCY_ERROR, f"NimbusDesk API http {status}", status
            ) from e
        except httpx.HTTPError as e:
            raise DomainFailure(DomainFailureKind.DEPENDENCY_ERROR, type(e).__name__) from e
        return response.json()

    async def create_ticket(self, token: str, key: str, subject: str, description: str) -> TicketWriteReceipt:
        try:
            response = await self._client.post(
                "/v1/tickets",
                json={"subject": subject, "description": description, "priority": "normal"},
                headers={"Authorization": f"Bearer {token}", "Idempotency-Key": key},
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            kind = (
                DomainFailureKind.REJECTED
                if e.response.is_client_error
                else DomainFailureKind.DEPENDENCY_ERROR
            )
            raise DomainFailure(kind, e.response.text[:200], e.response.status_code) from e
        except httpx.HTTPError as e:
            raise DomainFailure(DomainFailureKind.DEPENDENCY_ERROR, type(e).__name__) from e
        ticket = response.json()
        return TicketWriteReceipt(ticket["ticket_id"], bool(ticket.get("replayed")), response.status_code)
