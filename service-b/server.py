import json
import os
import sys
import threading
from concurrent import futures
import grpc

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

import capacity_pb2
import capacity_pb2_grpc


def load_config():
    default_path = os.path.abspath(
        os.path.join(CURRENT_DIR, "..", "assignment-config.json")
    )
    config_path = os.getenv("CONFIG_PATH", default_path)
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)


class CapacityServicer(capacity_pb2_grpc.CapacityServiceServicer):
    def __init__(self):
        self._lock = threading.Lock()
        self._load_initial_state()

    def _load_initial_state(self):
        cfg = load_config()
        self.initial_capacities = {
            k: int(v) for k, v in cfg["initial_capacities"].items()
        }
        self.capacities = dict(self.initial_capacities)
        self.active_reservations = {}
        self.released_transactions = set()

    def GetAvailability(self, request, context):
        with self._lock:
            rid = request.resource_id.strip()
            if rid not in self.capacities:
                context.abort(grpc.StatusCode.NOT_FOUND, f"Unknown resource_id: {rid}")
            return capacity_pb2.AvailabilityResponse(
                resource_id=rid,
                available_credits=self.capacities[rid],
                initial_credits=self.initial_capacities[rid],
            )

    def ReserveCapacity(self, request, context):
        with self._lock:
            tx_id = request.transaction_id.strip()
            rid = request.resource_id.strip()
            credits = request.credits

            if not tx_id or not rid or credits <= 0:
                context.abort(
                    grpc.StatusCode.INVALID_ARGUMENT,
                    "transaction_id, resource_id, and positive credits are required.",
                )
            if rid not in self.capacities:
                context.abort(grpc.StatusCode.NOT_FOUND, f"Unknown resource_id: {rid}")
            if tx_id in self.active_reservations or tx_id in self.released_transactions:
                context.abort(
                    grpc.StatusCode.ALREADY_EXISTS,
                    f"Transaction {tx_id} already processed.",
                )
            if self.capacities[rid] < credits:
                context.abort(
                    grpc.StatusCode.FAILED_PRECONDITION,
                    f"Insufficient credits on {rid}: available={self.capacities[rid]}, requested={credits}",
                )

            self.capacities[rid] -= credits
            self.active_reservations[tx_id] = {
                "resource_id": rid,
                "credits": credits,
            }
            return capacity_pb2.MutationResponse(
                success=True,
                resource_id=rid,
                remaining_credits=self.capacities[rid],
                message="Capacity reserved successfully.",
            )

    def AdjustCapacity(self, request, context):
        with self._lock:
            tx_id = request.transaction_id.strip()
            new_rid = request.new_resource_id.strip()
            new_credits = request.new_credits

            if not tx_id or not new_rid or new_credits <= 0:
                context.abort(
                    grpc.StatusCode.INVALID_ARGUMENT,
                    "transaction_id, new_resource_id, and positive new_credits are required.",
                )
            if tx_id in self.released_transactions:
                context.abort(
                    grpc.StatusCode.FAILED_PRECONDITION,
                    f"Transaction {tx_id} was already released.",
                )
            if tx_id not in self.active_reservations:
                context.abort(
                    grpc.StatusCode.NOT_FOUND,
                    f"Active reservation not found for transaction {tx_id}.",
                )
            if new_rid not in self.capacities:
                context.abort(
                    grpc.StatusCode.NOT_FOUND, f"Unknown resource_id: {new_rid}"
                )

            current = self.active_reservations[tx_id]
            old_rid = current["resource_id"]
            old_credits = current["credits"]

            if old_rid == new_rid:
                delta = new_credits - old_credits
                if delta > 0 and self.capacities[new_rid] < delta:
                    context.abort(
                        grpc.StatusCode.FAILED_PRECONDITION,
                        f"Insufficient credits on {new_rid}: available={self.capacities[new_rid]}, additional_needed={delta}",
                    )
                self.capacities[new_rid] -= delta
            else:
                if self.capacities[new_rid] < new_credits:
                    context.abort(
                        grpc.StatusCode.FAILED_PRECONDITION,
                        f"Insufficient credits on {new_rid}: available={self.capacities[new_rid]}, requested={new_credits}",
                    )
                self.capacities[old_rid] += old_credits
                self.capacities[new_rid] -= new_credits

            self.active_reservations[tx_id] = {
                "resource_id": new_rid,
                "credits": new_credits,
            }
            return capacity_pb2.MutationResponse(
                success=True,
                resource_id=new_rid,
                remaining_credits=self.capacities[new_rid],
                message="Capacity adjusted successfully.",
            )

    def ReleaseCapacity(self, request, context):
        with self._lock:
            tx_id = request.transaction_id.strip()
            if not tx_id:
                context.abort(
                    grpc.StatusCode.INVALID_ARGUMENT, "transaction_id is required."
                )
            if tx_id in self.released_transactions:
                context.abort(
                    grpc.StatusCode.FAILED_PRECONDITION,
                    f"Duplicate release rejected for transaction {tx_id}.",
                )
            if tx_id not in self.active_reservations:
                context.abort(
                    grpc.StatusCode.NOT_FOUND,
                    f"No active reservation found for transaction {tx_id}.",
                )

            reservation = self.active_reservations.pop(tx_id)
            rid = reservation["resource_id"]
            credits = reservation["credits"]

            self.capacities[rid] += credits
            self.released_transactions.add(tx_id)

            return capacity_pb2.MutationResponse(
                success=True,
                resource_id=rid,
                remaining_credits=self.capacities[rid],
                message="Capacity released successfully.",
            )

    def ResetCapacity(self, request, context):
        with self._lock:
            self._load_initial_state()
            return capacity_pb2.ResetResponse(
                success=True,
                capacities=self.capacities,
                message="Initial capacities reset successfully.",
            )


def serve():
    port = os.getenv("GRPC_PORT", "50051")
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=10))
    capacity_pb2_grpc.add_CapacityServiceServicer_to_server(
        CapacityServicer(), server
    )
    server.add_insecure_port(f"[::]:{port}")
    server.start()
    print(f"[Service B - Compute Credits gRPC] Listening on port {port} (Assignment 195)...")
    server.wait_for_termination()


if __name__ == "__main__":
    serve()