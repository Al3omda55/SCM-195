FROM python:3.12-slim

WORKDIR /app

COPY service-a/requirements.txt /app/service-a/requirements.txt
RUN pip install --no-cache-dir -r /app/service-a/requirements.txt

COPY assignment-config.json /app/assignment-config.json
COPY proto /app/proto
COPY service-a /app/service-a

RUN python -m grpc_tools.protoc -I/app/proto --python_out=/app/service-a --grpc_python_out=/app/service-a /app/proto/capacity.proto

ENV CONFIG_PATH=/app/assignment-config.json
ENV GRPC_SERVER_ADDR=service-b:50051
ENV PUBLIC_PORT=8000
ENV SOAP_PORT=8081

EXPOSE 8000 8081

CMD ["python", "/app/service-a/app.py"]