ARG BASE_IMAGE=alpine:3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f
FROM ${BASE_IMAGE}
RUN apk add --no-cache python3
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH=/opt/agent/bin:/usr/bin:/bin
RUN python3 -m venv /opt/agent
WORKDIR /app
COPY requirements-runtime.txt ./
RUN pip install --no-cache-dir --disable-pip-version-check --no-deps --only-binary :all: -r requirements-runtime.txt
COPY scripts.json ./
COPY hard/scripts.json hard/
COPY shop_agent/ shop_agent/
RUN mkdir runs && chown 10001:10001 runs
USER 10001:10001
EXPOSE 8765
ENTRYPOINT ["python", "-m", "shop_agent.server", "--host", "0.0.0.0"]
