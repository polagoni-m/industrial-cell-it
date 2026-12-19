# One image for every Python service: plant simulator, OPC UA server, Modbus
# gateway, historian logger, MES, DNP3 master, robot loader and test harness.
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends nftables \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY docker/fw.sh /usr/local/bin/fw.sh
RUN chmod +x /usr/local/bin/fw.sh
COPY requirements.txt requirements-robot.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-robot.txt

COPY pyproject.toml ./
COPY cell/ cell/
COPY robot/ robot/
COPY config/ config/
COPY tests/ tests/
COPY bench/ bench/
COPY tools/ tools/
COPY docs/ docs/
COPY plc/ plc/

ENV PYTHONPATH=/app \
    PYTHONUNBUFFERED=1
