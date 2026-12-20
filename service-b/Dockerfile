FROM python:3.12-slim

WORKDIR /app

COPY service-b/requirements.txt /app/service-b/requirements.txt
RUN pip install --no-cache-dir -r /app/service-b/requirements.txt

COPY assignment-config.json /app/assignment-config.json
COPY proto /app/proto
COPY service-b /app/service-b

RUN python -m grpc_tools.protoc -I/app/proto --python_out=/app/service-b --grpc_python_out=/app/service-b /app/proto/capacity.proto

ENV CONFIG_PATH=/app/assignment-config.json
ENV GRPC_PORT=50051

EXPOSE 50051

CMD ["python", "/app/service-b/server.py"]