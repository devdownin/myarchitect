FROM python:3.12-slim

ARG GITLEAKS_VERSION=8.24.2
ARG TRIVY_VERSION=0.77.0
ARG SYFT_VERSION=1.20.0
ARG OSV_SCANNER_VERSION=2.0.0
ARG HADOLINT_VERSION=2.12.0
ARG TRUFFLEHOG_VERSION=3.88.14

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    MYARCHITEC_HOME=/app

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    curl \
    ca-certificates \
    tar \
    libreoffice-writer \
    && rm -rf /var/lib/apt/lists/*

# Installer gitleaks, trivy, syft, osv-scanner, hadolint et trufflehog (multi-arch linux amd64/arm64)
RUN ARCH="$(dpkg --print-architecture)" \
    && if [ "$ARCH" = "amd64" ]; then GL_ARCH="x64"; TR_ARCH="64bit"; HL_ARCH="x86_64"; else GL_ARCH="arm64"; TR_ARCH="ARM64"; HL_ARCH="arm64"; fi \
    && curl -fsSL "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_linux_${GL_ARCH}.tar.gz" \
       | tar -xz -C /usr/local/bin gitleaks \
    && curl -fsSL "https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}/trivy_${TRIVY_VERSION}_Linux-${TR_ARCH}.tar.gz" \
       | tar -xz -C /usr/local/bin trivy \
    && curl -fsSL "https://github.com/anchore/syft/releases/download/v${SYFT_VERSION}/syft_${SYFT_VERSION}_linux_${ARCH}.tar.gz" \
       | tar -xz -C /usr/local/bin syft \
    && curl -fsSL "https://github.com/google/osv-scanner/releases/download/v${OSV_SCANNER_VERSION}/osv-scanner_linux_${ARCH}" \
       -o /usr/local/bin/osv-scanner \
    && curl -fsSL "https://github.com/hadolint/hadolint/releases/download/v${HADOLINT_VERSION}/hadolint-Linux-${HL_ARCH}" \
       -o /usr/local/bin/hadolint \
    && curl -fsSL "https://github.com/trufflesecurity/trufflehog/releases/download/v${TRUFFLEHOG_VERSION}/trufflehog_${TRUFFLEHOG_VERSION}_linux_${ARCH}.tar.gz" \
       | tar -xz -C /usr/local/bin trufflehog \
    && chmod +x /usr/local/bin/gitleaks /usr/local/bin/trivy /usr/local/bin/syft /usr/local/bin/osv-scanner /usr/local/bin/hadolint /usr/local/bin/trufflehog

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY schemas ./schemas
COPY templates ./templates
COPY skills ./skills
COPY src ./src

# Installer semgrep dans un venv isolé car semgrep épingle mcp==1.29.0 alors que myarchitec utilise mcp>=2.0
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir . \
    && python -m venv /opt/semgrep-venv \
    && /opt/semgrep-venv/bin/pip install --no-cache-dir --upgrade pip semgrep \
    && ln -s /opt/semgrep-venv/bin/semgrep /usr/local/bin/semgrep

RUN useradd --create-home --shell /bin/bash auditor \
    && mkdir -p /workspace /audit-output \
    && chown -R auditor:auditor /workspace /audit-output

USER auditor
WORKDIR /workspace

EXPOSE 8090

ENTRYPOINT ["myarchitec"]
CMD ["doctor"]
