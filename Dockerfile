FROM python:3.12-slim

ARG GITLEAKS_VERSION=8.24.2
ARG TRIVY_VERSION=0.60.0

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    curl \
    ca-certificates \
    tar \
    libreoffice-writer \
    && rm -rf /var/lib/apt/lists/*

# Installer gitleaks et trivy (multi-arch linux amd64/arm64)
RUN ARCH="$(dpkg --print-architecture)" \
    && if [ "$ARCH" = "amd64" ]; then GL_ARCH="x64"; TR_ARCH="64bit"; else GL_ARCH="arm64"; TR_ARCH="ARM64"; fi \
    && curl -fsSL "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_linux_${GL_ARCH}.tar.gz" \
       | tar -xz -C /usr/local/bin gitleaks \
    && curl -fsSL "https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}/trivy_${TRIVY_VERSION}_Linux-${TR_ARCH}.tar.gz" \
       | tar -xz -C /usr/local/bin trivy \
    && chmod +x /usr/local/bin/gitleaks /usr/local/bin/trivy

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY schemas ./schemas
COPY templates ./templates
COPY skills ./skills
COPY src ./src

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir . semgrep

RUN useradd --create-home --shell /bin/bash auditor \
    && mkdir -p /workspace /audit-output \
    && chown -R auditor:auditor /workspace /audit-output

USER auditor
WORKDIR /workspace

ENTRYPOINT ["myarchitec"]
CMD ["doctor"]
