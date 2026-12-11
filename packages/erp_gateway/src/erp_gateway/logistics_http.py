"""HttpLogisticsGateway: `LogisticsGateway` over the logistics-mock HTTP API (erp-integration §7).

`get_shipment` calls `GET /v1/shipments?blNumber=`; `list_events` calls the DCSA T&T 2.2
`GET /v2/events?transportDocumentReference=` and maps each event to a `Milestone`. Errors:
404 → NotFound; 5xx, transport errors, timeouts and malformed bodies → Unavailable."""

from __future__ import annotations

from typing import Literal

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from pydantic import ValidationError as PydanticValidationError

from common.errors import NotFound, Unavailable
from erp_gateway.status import Milestone
from erp_gateway.tracking import ShipmentInfo

EVENT_LIMIT = 1000


class _ShipmentBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    bl_number: str = Field(alias="blNumber")
    carrier_booking_reference: str = Field(alias="carrierBookingReference")
    carrier: str
    mode: str
    pol: str
    pod: str
    vessel: str
    voyage: str
    containers: list[str]


class _TransportCall(BaseModel):
    model_config = ConfigDict(extra="ignore")

    un_location_code: str | None = Field(default=None, alias="UNLocationCode")


class _DcsaEvent(BaseModel):
    model_config = ConfigDict(extra="ignore")

    event_type: Literal["SHIPMENT", "TRANSPORT", "EQUIPMENT"] = Field(alias="eventType")
    event_classifier_code: Literal["PLN", "EST", "ACT"] = Field(alias="eventClassifierCode")
    event_date_time: AwareDatetime = Field(alias="eventDateTime")
    event_created_date_time: AwareDatetime = Field(alias="eventCreatedDateTime")
    transport_event_type_code: str | None = Field(default=None, alias="transportEventTypeCode")
    equipment_event_type_code: str | None = Field(default=None, alias="equipmentEventTypeCode")
    shipment_event_type_code: str | None = Field(default=None, alias="shipmentEventTypeCode")
    empty_indicator_code: Literal["EMPTY", "LADEN"] | None = Field(
        default=None, alias="emptyIndicatorCode"
    )
    transport_call: _TransportCall | None = Field(default=None, alias="transportCall")

    def to_milestone(self) -> Milestone:
        code = {
            "TRANSPORT": self.transport_event_type_code,
            "EQUIPMENT": self.equipment_event_type_code,
            "SHIPMENT": self.shipment_event_type_code,
        }[self.event_type]
        if code is None:
            raise ValueError(f"{self.event_type} event without its event type code")
        location = self.transport_call.un_location_code if self.transport_call else None
        return Milestone(
            event_type=self.event_type,
            classifier=self.event_classifier_code,
            code=code,
            location=location or "",
            empty_indicator=self.empty_indicator_code,
            event_datetime=self.event_date_time,
            created_at=self.event_created_date_time,
        )


class HttpLogisticsGateway:
    """LogisticsGateway over HTTP. Owns one `httpx.AsyncClient`; call `aclose()` when done."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(base_url=base_url, timeout=timeout, transport=transport)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> HttpLogisticsGateway:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def _get(self, path: str, params: dict[str, str | int]) -> httpx.Response:
        try:
            response = await self._client.get(path, params=params)
        except httpx.TransportError as exc:  # connect/read errors and timeouts
            raise Unavailable(
                f"logistics service unreachable: {type(exc).__name__}",
                details={"path": path},
            ) from exc
        if response.status_code >= 500:
            raise Unavailable(
                f"logistics service error {response.status_code}",
                details={"path": path, "status": response.status_code},
            )
        return response

    async def get_shipment(self, bl_no: str) -> ShipmentInfo:
        response = await self._get("/v1/shipments", {"blNumber": bl_no})
        if response.status_code == 404:
            raise NotFound(f"shipment {bl_no} not found")
        body = self._parse(response, _ShipmentBody)
        return ShipmentInfo(
            bl_no=body.bl_number,
            carrier_booking_ref=body.carrier_booking_reference,
            carrier=body.carrier,
            mode=body.mode,
            pol=body.pol,
            pod=body.pod,
            vessel=body.vessel,
            voyage=body.voyage,
            container_nos=body.containers,
        )

    async def list_events(self, bl_no: str) -> list[Milestone]:
        response = await self._get(
            "/v2/events", {"transportDocumentReference": bl_no, "limit": EVENT_LIMIT}
        )
        if response.status_code == 404:
            raise NotFound(f"shipment {bl_no} not found")
        self._raise_for_status(response)
        try:
            raw = response.json()
            if not isinstance(raw, list):
                raise TypeError("events body is not a JSON array")
            events = [_DcsaEvent.model_validate(item) for item in raw]  # pyright: ignore[reportUnknownVariableType]
            return [e.to_milestone() for e in events]
        except (ValueError, TypeError) as exc:
            raise Unavailable("logistics service returned malformed events") from exc

    def _raise_for_status(self, response: httpx.Response) -> None:
        if response.status_code >= 400:
            raise Unavailable(
                f"logistics service rejected the request ({response.status_code})",
                details={"status": response.status_code},
                retryable=False,
            )

    def _parse[M: BaseModel](self, response: httpx.Response, model: type[M]) -> M:
        self._raise_for_status(response)
        try:
            return model.model_validate_json(response.content)
        except PydanticValidationError as exc:
            raise Unavailable("logistics service returned a malformed body") from exc


__all__ = ["HttpLogisticsGateway"]
