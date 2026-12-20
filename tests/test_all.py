import asyncio
import json
import os
import sys
import xml.etree.ElementTree as ET
import grpc
import httpx
import websockets

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT_DIR)
sys.path.insert(0, os.path.join(ROOT_DIR, "service-b"))

import capacity_pb2
import capacity_pb2_grpc
from scripts.generate_tokens import create_token, get_secret

REST_URL = os.getenv("REST_URL", "http://localhost:8000")
SOAP_URL = os.getenv("SOAP_URL", "http://localhost:8081/soap")
WS_URL = os.getenv("WS_URL", "ws://localhost:8000/ws")
GRPC_ADDR = os.getenv("GRPC_SERVER_ADDR", "localhost:50051")


def soap_get_credits(resource_id: str) -> tuple[int, str, int | None]:
    xml_payload = f"""<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" xmlns:tns="http://scm195.local/availability">
  <soap:Body>
    <tns:GetAvailabilityRequest>
      <tns:resource_id>{resource_id}</tns:resource_id>
    </tns:GetAvailabilityRequest>
  </soap:Body>
</soap:Envelope>"""
    resp = httpx.post(
        SOAP_URL,
        content=xml_payload,
        headers={"Content-Type": "text/xml; charset=utf-8"},
        timeout=5.0,
    )
    credits = None
    if resp.status_code == 200:
        root = ET.fromstring(resp.text)
        for elem in root.iter():
            if elem.tag.endswith("available_credits") and elem.text:
                credits = int(elem.text.strip())
    return resp.status_code, resp.text, credits


async def run_all_tests():
    secret = get_secret()
    user_token = create_token("student-194", "user", secret)
    admin_token = create_token("admin-195", "admin", secret)
    expired_token = create_token("student-194", "admin", secret, expires_minutes=-5)
    bad_sig_token = create_token("student-194", "admin", "invalid-secret-key-99999")
    bad_aud_token = create_token("student-194", "admin", secret, audience="wrong-audience")

    user_headers = {"Authorization": f"Bearer {user_token}"}
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    print("==========================================")
    print("SCM-195 AUTOMATED VERIFICATION SUITE")
    print("==========================================\n")

    # 1. Reset initial state
    r = httpx.post(f"{REST_URL}/api/reset", headers=admin_headers)
    assert r.status_code == 200, f"Reset failed: {r.text}"
    print("[PASS] 1. Initial state reset: 195-R1=215, 195-R2=220, 195-R3=225")

    # Export OpenAPI & WSDL contracts for repository submission
    os.makedirs(os.path.join(ROOT_DIR, "contracts"), exist_ok=True)
    openapi_spec = httpx.get(f"{REST_URL}/openapi.json").json()
    with open(os.path.join(ROOT_DIR, "contracts", "openapi.json"), "w", encoding="utf-8") as f:
        json.dump(openapi_spec, f, indent=2)
    wsdl_text = httpx.get(f"{SOAP_URL}?wsdl").text
    with open(os.path.join(ROOT_DIR, "contracts", "availability.wsdl"), "w", encoding="utf-8") as f:
        f.write(wsdl_text)
    print("[PASS] 2. Exported OpenAPI (contracts/openapi.json) and WSDL (contracts/availability.wsdl)")

    # 3. JWT Security Tests (Missing, Invalid Signature, Expired, Wrong Audience)
    assert httpx.get(f"{REST_URL}/api/allocations/any").status_code == 401
    assert httpx.get(
        f"{REST_URL}/api/allocations/any",
        headers={"Authorization": f"Bearer {bad_sig_token}"},
    ).status_code == 401
    assert httpx.get(
        f"{REST_URL}/api/allocations/any",
        headers={"Authorization": f"Bearer {expired_token}"},
    ).status_code == 401
    assert httpx.get(
        f"{REST_URL}/api/allocations/any",
        headers={"Authorization": f"Bearer {bad_aud_token}"},
    ).status_code == 401
    print("[PASS] 3. JWT validation rejected missing, invalid-signature, expired, and wrong-audience tokens (HTTP 401)")

    # 4. Business Rule Boundaries (Max 2 instances, min 1 instance)
    # 0 instances -> 422
    r_zero = httpx.post(
        f"{REST_URL}/api/allocations",
        headers=user_headers,
        json={"resource_id": "195-R1", "workload_name": "zero-test", "standard_instances": 0, "premium_instances": 0},
    )
    assert r_zero.status_code == 422
    # 3 instances -> 422
    r_three = httpx.post(
        f"{REST_URL}/api/allocations",
        headers=user_headers,
        json={"resource_id": "195-R1", "workload_name": "over-limit", "standard_instances": 2, "premium_instances": 1},
    )
    assert r_three.status_code == 422
    # Verify state unchanged (still 215)
    _, _, credits_now = soap_get_credits("195-R1")
    assert credits_now == 215
    print("[PASS] 4. Business rule boundaries enforced (0 and 3 instances rejected with 422; state unchanged at 215)")

    # 5. REST POST + GET + SOAP Verification
    # 1 standard (1) + 1 premium (2) = 3 credits -> remaining 212
    r_create = httpx.post(
        f"{REST_URL}/api/allocations",
        headers=user_headers,
        json={"resource_id": "195-R1", "workload_name": "cloud-node-1", "standard_instances": 1, "premium_instances": 1},
    )
    assert r_create.status_code == 201, r_create.text
    tx_data = r_create.json()
    tx_id = tx_data["transaction_id"]
    assert tx_data["credits_charged"] == 3
    assert tx_data["remaining_capacity"] == 212

    r_get = httpx.get(f"{REST_URL}/api/allocations/{tx_id}", headers=user_headers)
    assert r_get.status_code == 200
    assert r_get.json()["transaction_id"] == tx_id

    soap_code, _, soap_credits = soap_get_credits("195-R1")
    assert soap_code == 200 and soap_credits == 212
    print(f"[PASS] 5. REST POST & GET succeeded ({tx_id}, charged 3 credits); SOAP confirmed 212 credits remaining")

    # 6. SOAP Fault for Invalid Resource ID
    fault_code, fault_xml, _ = soap_get_credits("195-DOES-NOT-EXIST")
    assert fault_code == 500 and "Fault" in fault_xml
    print("[PASS] 6. SOAP returned valid SOAP Fault for invalid resource ID")

    # 7. Role Restrictions (Non-admin PUT/DELETE -> 403, State Unchanged)
    r_put_forbid = httpx.put(
        f"{REST_URL}/api/allocations/{tx_id}",
        headers=user_headers,
        json={"resource_id": "195-R1", "workload_name": "hack", "standard_instances": 1, "premium_instances": 0},
    )
    assert r_put_forbid.status_code == 403
    r_del_forbid = httpx.delete(f"{REST_URL}/api/allocations/{tx_id}", headers=user_headers)
    assert r_del_forbid.status_code == 403
    _, _, soap_credits_after_403 = soap_get_credits("195-R1")
    assert soap_credits_after_403 == 212
    print("[PASS] 7. Non-admin PUT/DELETE rejected with HTTP 403; state unchanged at 212")

    # 8. Admin PUT & DELETE + Direct gRPC Duplicate Release Prevention
    # Update to 2 premium instances (4 credits) -> remaining 211
    r_put_ok = httpx.put(
        f"{REST_URL}/api/allocations/{tx_id}",
        headers=admin_headers,
        json={"resource_id": "195-R1", "workload_name": "cloud-node-1-upgraded", "standard_instances": 0, "premium_instances": 2},
    )
    assert r_put_ok.status_code == 200
    assert r_put_ok.json()["remaining_capacity"] == 211

    # Delete allocation -> releases 4 credits -> remaining 215
    r_del_ok = httpx.delete(f"{REST_URL}/api/allocations/{tx_id}", headers=admin_headers)
    assert r_del_ok.status_code == 200
    assert r_del_ok.json()["remaining_capacity"] == 215

    # Verify gRPC duplicate release is rejected directly on Service B
    channel = grpc.insecure_channel(GRPC_ADDR)
    stub = capacity_pb2_grpc.CapacityServiceStub(channel)
    dup_rejected = False
    try:
        stub.ReleaseCapacity(capacity_pb2.ReleaseRequest(transaction_id=tx_id))
    except grpc.RpcError as err:
        if err.code() == grpc.StatusCode.FAILED_PRECONDITION:
            dup_rejected = True
    assert dup_rejected, "Duplicate release was not rejected by Service B"
    _, _, credits_after_dup = soap_get_credits("195-R1")
    assert credits_after_dup == 215
    print("[PASS] 8. Admin PUT & DELETE succeeded; gRPC duplicate release rejected and state stayed 215")

    # 9. Insufficient Capacity Test (State Unchanged on Failure)
    # Allocate 53 * 4 = 212 credits on 195-R1 (leaving 3 credits)
    for i in range(53):
        resp = httpx.post(
            f"{REST_URL}/api/allocations",
            headers=user_headers,
            json={"resource_id": "195-R1", "workload_name": f"batch-{i}", "standard_instances": 0, "premium_instances": 2},
        )
        assert resp.status_code == 201
    # Now only 3 credits left; try allocating 4 credits (2 premium) -> must fail with 409
    r_insuff = httpx.post(
        f"{REST_URL}/api/allocations",
        headers=user_headers,
        json={"resource_id": "195-R1", "workload_name": "too-big", "standard_instances": 0, "premium_instances": 2},
    )
    assert r_insuff.status_code == 409
    _, _, rem_after_insuff = soap_get_credits("195-R1")
    assert rem_after_insuff == 3
    print("[PASS] 9. Insufficient capacity rejected with HTTP 409; remaining credits unchanged at 3")

    # Reset before WebSocket test
    httpx.post(f"{REST_URL}/api/reset", headers=admin_headers)

    # 10. WebSocket Authentication, Subscription Validation & Live Notifications on Same Connection
    ws_rejected = False
    try:
        async with websockets.connect(
            WS_URL, additional_headers={"Authorization": f"Bearer {bad_sig_token}"}
        ) as bad_ws:
            await bad_ws.recv()
    except Exception:
        ws_rejected = True
    assert ws_rejected, "WebSocket handshake with invalid JWT should be rejected"

    async with websockets.connect(
        WS_URL, additional_headers={"Authorization": f"Bearer {user_token}"}
    ) as ws:
        welcome = json.loads(await ws.recv())
        assert welcome["type"] == "connected"

        # Invalid subscription validation
        await ws.send(json.dumps({"action": "subscribe", "resource_id": "195-INVALID"}))
        err_msg = json.loads(await ws.recv())
        assert err_msg["type"] == "error"

        # Valid subscription to 195-R2 (initial 220)
        await ws.send(json.dumps({"action": "subscribe", "resource_id": "195-R2"}))
        ack_msg = json.loads(await ws.recv())
        assert ack_msg["type"] == "subscribed" and ack_msg["resource_id"] == "195-R2"

        # Trigger REST POST, PUT, DELETE on 195-R2 and verify notifications on same open WS connection
        async with httpx.AsyncClient() as async_client:
            c_resp = await async_client.post(
                f"{REST_URL}/api/allocations",
                headers=user_headers,
                json={"resource_id": "195-R2", "workload_name": "ws-test", "standard_instances": 2, "premium_instances": 0},
            )
            ws_tx_id = c_resp.json()["transaction_id"]
            ev1 = json.loads(await asyncio.wait_for(ws.recv(), timeout=3.0))
            assert ev1 == {
                "transaction_id": ws_tx_id,
                "resource_id": "195-R2",
                "event_type": "CREATED",
                "remaining_capacity": 218,
            }

            await async_client.put(
                f"{REST_URL}/api/allocations/{ws_tx_id}",
                headers=admin_headers,
                json={"resource_id": "195-R2", "workload_name": "ws-test-upd", "standard_instances": 1, "premium_instances": 0},
            )
            ev2 = json.loads(await asyncio.wait_for(ws.recv(), timeout=3.0))
            assert ev2 == {
                "transaction_id": ws_tx_id,
                "resource_id": "195-R2",
                "event_type": "UPDATED",
                "remaining_capacity": 219,
            }

            await async_client.delete(
                f"{REST_URL}/api/allocations/{ws_tx_id}",
                headers=admin_headers,
            )
            ev3 = json.loads(await asyncio.wait_for(ws.recv(), timeout=3.0))
            assert ev3 == {
                "transaction_id": ws_tx_id,
                "resource_id": "195-R2",
                "event_type": "CANCELLED",
                "remaining_capacity": 220,
            }

    print("[PASS] 10. WebSocket JWT check, subscription validation, and CREATED/UPDATED/CANCELLED events verified on same connection")
    print("\n==========================================")
    print("ALL 10 TEST SUITES PASSED SUCCESSFULLY!")
    print("==========================================")


if __name__ == "__main__":
    asyncio.run(run_all_tests())