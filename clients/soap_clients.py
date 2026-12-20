import os
import httpx

SOAP_URL = os.getenv("SOAP_URL", "http://localhost:8081/soap")


def query_soap_availability(resource_id: str):
    xml_payload = f"""<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" xmlns:tns="http://scm195.local/availability">
  <soap:Body>
    <tns:GetAvailabilityRequest>
      <tns:resource_id>{resource_id}</tns:resource_id>
    </tns:GetAvailabilityRequest>
  </soap:Body>
</soap:Envelope>"""

    headers = {
        "Content-Type": "text/xml; charset=utf-8",
        "SOAPAction": "http://scm195.local/availability/GetAvailability",
    }
    resp = httpx.post(SOAP_URL, content=xml_payload, headers=headers, timeout=5.0)
    print(f"--- SOAP Request for resource_id='{resource_id}' (HTTP {resp.status_code}) ---")
    print(resp.text)
    print()


if __name__ == "__main__":
    print("=== 1. Fetching WSDL Contract ===")
    wsdl_resp = httpx.get(f"{SOAP_URL}?wsdl", timeout=5.0)
    print(f"WSDL HTTP Status: {wsdl_resp.status_code}, Length: {len(wsdl_resp.text)} bytes\n")

    print("=== 2. Valid Resource Query (195-R1) ===")
    query_soap_availability("195-R1")

    print("=== 3. Invalid Resource Query (Triggers SOAP Fault) ===")
    query_soap_availability("195-UNKNOWN")