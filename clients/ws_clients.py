import asyncio
import json
import os
import sys
import websockets

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from scripts.generate_tokens import create_token, get_secret


async def listen_notifications(resource_id: str = "195-R1"):
    secret = get_secret()
    token = create_token("ws-viewer-194", "user", secret)
    ws_url = os.getenv("WS_URL", "ws://localhost:8000/ws")

    print(f"Connecting to {ws_url} ...")
    async with websockets.connect(
        ws_url, additional_headers={"Authorization": f"Bearer {token}"}
    ) as ws:
        welcome = await ws.recv()
        print(f"[Server]: {welcome}")

        sub_msg = {"action": "subscribe", "resource_id": resource_id}
        await ws.send(json.dumps(sub_msg))
        ack = await ws.recv()
        print(f"[Subscription Ack]: {ack}")
        print(f"\nListening for real-time events on {resource_id} (Press Ctrl+C to stop)...")

        while True:
            event = await ws.recv()
            print(f"[NOTIFICATION]: {event}")


if __name__ == "__main__":
    target_resource = sys.argv[1] if len(sys.argv) > 1 else "195-R1"
    try:
        asyncio.run(listen_notifications(target_resource))
    except KeyboardInterrupt:
        print("\nWebSocket client closed.")