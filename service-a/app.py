import asyncio
import json
import os
import sys
import threading
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Dict, List, Literal, Optional, Set

import grpc
import jwt
import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect, status
from fastapi.responses import Response
from pydantic import BaseModel, Field, model_validator

# Ensure local directory is in sys.path so generated proto modules import cleanly
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

import capacity_pb2
import capacity_pb2_grpc


def load_config() -> dict:
    default_path = os.path.abspath(
        os.path.join(CURRENT_DIR, "..", "assignment-config.json")
    )
    config_path = os.getenv("CONFIG_PATH", default_path)
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)


CONFIG = load_config()
ASSIGNMENT_NUMBER = CONFIG["assignment_number"]
VALID_RESOURCES = set(CONFIG["initial_capacities"].keys())
RULE = CONFIG["business_rule"]
STD_COST = int(RULE["standard_instance_cost"])
PREM_COST = int(RULE["premium_instance_cost"])
MIN_INSTANCES = int(RULE["min_instances_per_allocation"])
MAX_INSTANCES = int(RULE["max_instances_per_allocation"])

GRPC_TARGET = os.getenv("GRPC_SERVER_ADDR", "localhost:50051")
JWT_ISSUER = os.getenv("JWT_ISSUER", "scm-195-auth")
JWT_AUDIENCE = os.getenv("JWT_AUDIENCE", "scm-195-api")
JWT_ALGORITHM = "HS256"


def get_jwt_secret() -> str:
    secret = os.getenv("JWT_SECRET", "")
    if len(secret) < 16:
        raise RuntimeError(
            "JWT_SECRET environment variable must be set at runtime (minimum 16 characters)."
        )
    return secret


def get_grpc_stub() -> capacity_pb2_grpc.CapacityServiceStub:
    channel = grpc.insecure_channel(GRPC_TARGET)
    return capacity_pb2_grpc.CapacityServiceStub(channel)


def map_grpc_error(err: grpc.RpcError) -> HTTPException:
    code = err.code()
    details = err.details() or "gRPC service error"
    if code == grpc.StatusCode.INVALID_ARGUMENT:
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=details)
    if code == grpc.StatusCode.NOT_FOUND:
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=details)
    if code in (grpc.StatusCode.FAILED_PRECONDITION, grpc.StatusCode.ALREADY_EXISTS):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=details)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=f"Compute credits gRPC service unavailable: {details}",
    )


def verify_jwt_token(token: str) -> dict:
    secret = get_jwt_secret()
    try:
        payload = jwt.decode(
            token,
            secret,
            algorithms=[JWT_ALGORITHM],
            issuer=JWT_ISSUER,
            audience=JWT_AUDIENCE,
            options={"require": ["exp", "iss", "aud", "sub", "role"]},
        )
        return payload
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="JWT token has expired."
        )
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid JWT token: {str(exc)}",
        )


def get_current_user(authorization: Optional[str] = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or malformed Authorization Bearer token.",
        )
    token = authorization.split(" ", 1)[1].strip()
    return verify_jwt_token(token)


def require_admin(user: dict = Depends(get_current_user)) -> dict:
    if user.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator role is required for this operation.",
        )
    return user


# -------------------- Pydantic Models & OpenAPI Examples --------------------

class AllocationRequest(BaseModel):
    resource_id: str = Field(..., examples=["195-R1"])
    workload_name: str = Field(..., min_length=1, max_length=100, examples=["ml-training-node"])
    standard_instances: int = Field(default=0, ge=0, examples=[1])
    premium_instances: int = Field(default=0, ge=0, examples=[1])

    @model_validator(mode="after")
    def validate_business_rule(self):
        if self.resource_id not in VALID_RESOURCES:
            raise ValueError(
                f"Invalid resource_id '{self.resource_id}'. Allowed: {sorted(VALID_RESOURCES)}"
            )
        total_instances = self.standard_instances + self.premium_instances
        if total_instances < MIN_INSTANCES or total_instances > MAX_INSTANCES:
            raise ValueError(
                f"Business rule violation: total instances must be between {MIN_INSTANCES} and {MAX_INSTANCES} (got {total_instances})."
            )
        return self

    def compute_credits(self) -> int:
        return (self.standard_instances * STD_COST) + (self.premium_instances * PREM_COST)


class AllocationResponse(BaseModel):
    transaction_id: str = Field(..., examples=["alloc-a1b2c3d4"])
    resource_id: str = Field(..., examples=["195-R1"])
    workload_name: str = Field(..., examples=["ml-training-node"])
    standard_instances: int = Field(..., examples=[1])
    premium_instances: int = Field(..., examples=[1])
    credits_charged: int = Field(..., examples=[3])
    remaining_capacity: int = Field(..., examples=[212])
    status: Literal["ACTIVE", "CANCELLED"] = Field(..., examples=["ACTIVE"])
    updated_at: str = Field(..., examples=["2026-12-16T18:00:00+00:00"])


# -------------------- In-Memory Transaction Store & WS Hub --------------------

transactions_lock = threading.Lock()
transactions_db: Dict[str, dict] = {}


class SubscriptionManager:
    def __init__(self):
        self.subscriptions: Dict[str, Set[WebSocket]] = {rid: set() for rid in VALID_RESOURCES}

    async def subscribe(self, resource_id: str, websocket: WebSocket):
        self.subscriptions[resource_id].add(websocket)

    def disconnect(self, websocket: WebSocket):
        for subs in self.subscriptions.values():
            subs.discard(websocket)

    async def broadcast_event(
        self, transaction_id: str, resource_id: str, event_type: str, remaining_capacity: int
    ):
        payload = {
            "transaction_id": transaction_id,
            "resource_id": resource_id,
            "event_type": event_type,
            "remaining_capacity": remaining_capacity,
        }
        dead_sockets: List[WebSocket] = []
        for ws in list(self.subscriptions.get(resource_id, set())):
            try:
                await ws.send_json(payload)
            except Exception:
                dead_sockets.append(ws)
        for ws in dead_sockets:
            self.disconnect(ws)


ws_manager = SubscriptionManager()


# -------------------- Public REST + WebSocket Application (Port 8000) --------------------

public_app = FastAPI(
    title="SCM-195 Cloud Allocation Service (Service A)",
    description=(
        "Manages cloud compute allocations (REST & WebSocket) and integrates with "
        "Service B (Compute Credits) via gRPC. Business rule: Standard=1 credit, "
        "Premium=2 credits, max 2 instances per allocation."
    ),
    version="1.0.0",
)


@public_app.on_event("startup")
def validate_startup_config():
    get_jwt_secret()


@public_app.get("/health", tags=["System"])
def health_check():
    return {"status": "ok", "assignment": ASSIGNMENT_NUMBER, "service": "service-a"}


@public_app.post(
    "/api/allocations",
    response_model=AllocationResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Allocations"],
)
async def create_allocation(
    req: AllocationRequest, user: dict = Depends(get_current_user)
):
    credits_needed = req.compute_credits()
    tx_id = f"alloc-{uuid.uuid4().hex[:8]}"

    with transactions_lock:
        stub = get_grpc_stub()
        try:
            grpc_resp = stub.ReserveCapacity(
                capacity_pb2.ReserveRequest(
                    transaction_id=tx_id,
                    resource_id=req.resource_id,
                    credits=credits_needed,
                ),
                timeout=3.0,
            )
        except grpc.RpcError as err:
            raise map_grpc_error(err)

        record = {
            "transaction_id": tx_id,
            "resource_id": req.resource_id,
            "workload_name": req.workload_name,
            "standard_instances": req.standard_instances,
            "premium_instances": req.premium_instances,
            "credits_charged": credits_needed,
            "remaining_capacity": grpc_resp.remaining_credits,
            "status": "ACTIVE",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        transactions_db[tx_id] = record

    await ws_manager.broadcast_event(
        transaction_id=tx_id,
        resource_id=req.resource_id,
        event_type="CREATED",
        remaining_capacity=grpc_resp.remaining_credits,
    )
    return record


@public_app.get(
    "/api/allocations/{transaction_id}",
    response_model=AllocationResponse,
    tags=["Allocations"],
)
def get_allocation(transaction_id: str, user: dict = Depends(get_current_user)):
    with transactions_lock:
        record = transactions_db.get(transaction_id)
        if not record:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Allocation '{transaction_id}' not found.",
            )
        return record


@public_app.put(
    "/api/allocations/{transaction_id}",
    response_model=AllocationResponse,
    tags=["Allocations"],
)
async def update_allocation(
    transaction_id: str,
    req: AllocationRequest,
    admin: dict = Depends(require_admin),
):
    new_credits = req.compute_credits()
    old_resource_id = None

    with transactions_lock:
        existing = transactions_db.get(transaction_id)
        if not existing:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Allocation '{transaction_id}' not found.",
            )
        if existing["status"] != "ACTIVE":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Cannot update cancelled allocation '{transaction_id}'.",
            )

        old_resource_id = existing["resource_id"]
        stub = get_grpc_stub()
        try:
            grpc_resp = stub.AdjustCapacity(
                capacity_pb2.AdjustRequest(
                    transaction_id=transaction_id,
                    new_resource_id=req.resource_id,
                    new_credits=new_credits,
                ),
                timeout=3.0,
            )
        except grpc.RpcError as err:
            raise map_grpc_error(err)

        updated_record = {
            "transaction_id": transaction_id,
            "resource_id": req.resource_id,
            "workload_name": req.workload_name,
            "standard_instances": req.standard_instances,
            "premium_instances": req.premium_instances,
            "credits_charged": new_credits,
            "remaining_capacity": grpc_resp.remaining_credits,
            "status": "ACTIVE",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        transactions_db[transaction_id] = updated_record

    await ws_manager.broadcast_event(
        transaction_id=transaction_id,
        resource_id=req.resource_id,
        event_type="UPDATED",
        remaining_capacity=grpc_resp.remaining_credits,
    )

    if old_resource_id and old_resource_id != req.resource_id:
        try:
            old_avail = get_grpc_stub().GetAvailability(
                capacity_pb2.GetAvailabilityRequest(resource_id=old_resource_id),
                timeout=3.0,
            )
            await ws_manager.broadcast_event(
                transaction_id=transaction_id,
                resource_id=old_resource_id,
                event_type="UPDATED",
                remaining_capacity=old_avail.available_credits,
            )
        except grpc.RpcError:
            pass

    return updated_record


@public_app.delete(
    "/api/allocations/{transaction_id}",
    response_model=AllocationResponse,
    tags=["Allocations"],
)
async def cancel_allocation(
    transaction_id: str, admin: dict = Depends(require_admin)
):
    with transactions_lock:
        existing = transactions_db.get(transaction_id)
        if not existing:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Allocation '{transaction_id}' not found.",
            )
        if existing["status"] == "CANCELLED":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Allocation '{transaction_id}' is already cancelled.",
            )

        stub = get_grpc_stub()
        try:
            grpc_resp = stub.ReleaseCapacity(
                capacity_pb2.ReleaseRequest(transaction_id=transaction_id),
                timeout=3.0,
            )
        except grpc.RpcError as err:
            raise map_grpc_error(err)

        existing["status"] = "CANCELLED"
        existing["remaining_capacity"] = grpc_resp.remaining_credits
        existing["updated_at"] = datetime.now(timezone.utc).isoformat()
        cancelled_record = dict(existing)

    await ws_manager.broadcast_event(
        transaction_id=transaction_id,
        resource_id=cancelled_record["resource_id"],
        event_type="CANCELLED",
        remaining_capacity=grpc_resp.remaining_credits,
    )
    return cancelled_record


@public_app.post("/api/reset", tags=["System"])
def reset_all_data(admin: dict = Depends(require_admin)):
    with transactions_lock:
        stub = get_grpc_stub()
        try:
            grpc_resp = stub.ResetCapacity(capacity_pb2.ResetRequest(), timeout=3.0)
        except grpc.RpcError as err:
            raise map_grpc_error(err)
        transactions_db.clear()
        return {
            "status": "reset",
            "capacities": dict(grpc_resp.capacities),
            "message": grpc_resp.message,
        }


@public_app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    auth_header = websocket.headers.get("authorization", "")
    token = ""
    if auth_header.startswith("Bearer "):
        token = auth_header.split(" ", 1)[1].strip()
    elif "token" in websocket.query_params:
        token = websocket.query_params["token"].strip()

    if not token:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Missing JWT token")
        return

    try:
        user = verify_jwt_token(token)
    except HTTPException as exc:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason=exc.detail)
        return

    await websocket.accept()
    await websocket.send_json(
        {
            "type": "connected",
            "user": user.get("sub"),
            "available_resources": sorted(VALID_RESOURCES),
        }
    )

    try:
        while True:
            raw_msg = await websocket.receive_text()
            try:
                data = json.loads(raw_msg)
            except json.JSONDecodeError:
                await websocket.send_json(
                    {"type": "error", "message": "Invalid JSON payload."}
                )
                continue

            action = data.get("action")
            rid = str(data.get("resource_id", "")).strip()

            if action != "subscribe":
                await websocket.send_json(
                    {
                        "type": "error",
                        "message": "Unsupported action. Use {'action': 'subscribe', 'resource_id': '195-R1'}.",
                    }
                )
                continue

            if rid not in VALID_RESOURCES:
                await websocket.send_json(
                    {
                        "type": "error",
                        "message": f"Invalid resource_id '{rid}'. Valid: {sorted(VALID_RESOURCES)}",
                    }
                )
                continue

            await ws_manager.subscribe(rid, websocket)
            await websocket.send_json(
                {
                    "type": "subscribed",
                    "resource_id": rid,
                    "message": f"Subscribed to notifications for {rid}.",
                }
            )
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)


# -------------------- Internal SOAP 1.1 + WSDL Application (Port 8081) --------------------

soap_app = FastAPI(title="SCM-195 Internal SOAP 1.1 Availability Service", docs_url=None, redoc_url=None)

WSDL_TEMPLATE = """<?xml version="1.0" encoding="UTF-8"?>
<definitions name="AvailabilityService"
             targetNamespace="http://scm195.local/availability"
             xmlns:tns="http://scm195.local/availability"
             xmlns:soap="http://schemas.xmlsoap.org/wsdl/soap/"
             xmlns:xsd="http://www.w3.org/2001/XMLSchema"
             xmlns="http://schemas.xmlsoap.org/wsdl/">

  <types>
    <xsd:schema targetNamespace="http://scm195.local/availability">
      <xsd:element name="GetAvailabilityRequest">
        <xsd:complexType>
          <xsd:sequence>
            <xsd:element name="resource_id" type="xsd:string"/>
          </xsd:sequence>
        </xsd:complexType>
      </xsd:element>
      <xsd:element name="GetAvailabilityResponse">
        <xsd:complexType>
          <xsd:sequence>
            <xsd:element name="resource_id" type="xsd:string"/>
            <xsd:element name="available_credits" type="xsd:int"/>
            <xsd:element name="initial_credits" type="xsd:int"/>
          </xsd:sequence>
        </xsd:complexType>
      </xsd:element>
    </xsd:schema>
  </types>

  <message name="GetAvailabilityInput">
    <part name="parameters" element="tns:GetAvailabilityRequest"/>
  </message>
  <message name="GetAvailabilityOutput">
    <part name="parameters" element="tns:GetAvailabilityResponse"/>
  </message>

  <portType name="AvailabilityPortType">
    <operation name="GetAvailability">
      <input message="tns:GetAvailabilityInput"/>
      <output message="tns:GetAvailabilityOutput"/>
    </operation>
  </portType>

  <binding name="AvailabilitySoapBinding" type="tns:AvailabilityPortType">
    <soap:binding style="document" transport="http://schemas.xmlsoap.org/soap/http"/>
    <operation name="GetAvailability">
      <soap:operation soapAction="http://scm195.local/availability/GetAvailability"/>
      <input><soap:body use="literal"/></input>
      <output><soap:body use="literal"/></output>
    </operation>
  </binding>

  <service name="AvailabilityService">
    <port name="AvailabilityPort" binding="tns:AvailabilitySoapBinding">
      <soap:address location="http://localhost:8081/soap"/>
    </port>
  </service>
</definitions>
"""


def build_soap_fault(fault_code: str, fault_string: str) -> Response:
    xml_body = f"""<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
  <soap:Body>
    <soap:Fault>
      <faultcode>{fault_code}</faultcode>
      <faultstring>{fault_string}</faultstring>
    </soap:Fault>
  </soap:Body>
</soap:Envelope>"""
    return Response(content=xml_body, status_code=500, media_type="text/xml; charset=utf-8")


@soap_app.get("/soap")
def get_wsdl(request: Request):
    if "wsdl" in request.query_params:
        return Response(content=WSDL_TEMPLATE, media_type="text/xml; charset=utf-8")
    return build_soap_fault("soap:Client", "Use GET /soap?wsdl for WSDL contract or POST /soap with SOAP 1.1 Envelope.")


@soap_app.post("/soap")
async def handle_soap_request(request: Request):
    raw_xml = await request.body()
    try:
        root = ET.fromstring(raw_xml)
    except ET.ParseError as exc:
        return build_soap_fault("soap:Client", f"Malformed XML: {str(exc)}")

    resource_id = None
    for elem in root.iter():
        tag_name = elem.tag.split("}")[-1] if "}" in elem.tag else elem.tag
        if tag_name == "resource_id" and elem.text:
            resource_id = elem.text.strip()
            break

    if not resource_id:
        return build_soap_fault("soap:Client", "Missing resource_id in GetAvailabilityRequest.")

    stub = get_grpc_stub()
    try:
        avail = stub.GetAvailability(
            capacity_pb2.GetAvailabilityRequest(resource_id=resource_id),
            timeout=3.0,
        )
    except grpc.RpcError as err:
        fault_code = (
            "soap:Client"
            if err.code() in (grpc.StatusCode.NOT_FOUND, grpc.StatusCode.INVALID_ARGUMENT)
            else "soap:Server"
        )
        return build_soap_fault(fault_code, err.details() or "gRPC error")

    response_xml = f"""<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" xmlns:tns="http://scm195.local/availability">
  <soap:Body>
    <tns:GetAvailabilityResponse>
      <tns:resource_id>{avail.resource_id}</tns:resource_id>
      <tns:available_credits>{avail.available_credits}</tns:available_credits>
      <tns:initial_credits>{avail.initial_credits}</tns:initial_credits>
    </tns:GetAvailabilityResponse>
  </soap:Body>
</soap:Envelope>"""
    return Response(content=response_xml, status_code=200, media_type="text/xml; charset=utf-8")


async def run_servers():
    public_port = int(os.getenv("PUBLIC_PORT", "8000"))
    soap_port = int(os.getenv("SOAP_PORT", "8081"))

    config_public = uvicorn.Config(public_app, host="0.0.0.0", port=public_port, log_level="info")
    config_soap = uvicorn.Config(soap_app, host="0.0.0.0", port=soap_port, log_level="info")

    server_public = uvicorn.Server(config_public)
    server_soap = uvicorn.Server(config_soap)

    await asyncio.gather(server_public.serve(), server_soap.serve())


if __name__ == "__main__":
    asyncio.run(run_servers())