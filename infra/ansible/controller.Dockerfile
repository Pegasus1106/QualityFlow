# Ansible controller with the AWS Session Manager plugin; nothing is installed on the operator laptop.
FROM python:3.12.16-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
ARG TARGETARCH
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates socat unzip \
 && A=$([ "$TARGETARCH" = "arm64" ] && echo ubuntu_arm64 || echo ubuntu_64bit) \
 && curl -fsSL -o /tmp/smp.deb "https://s3.amazonaws.com/session-manager-downloads/plugin/latest/$A/session-manager-plugin.deb" \
 && dpkg -i /tmp/smp.deb && rm /tmp/smp.deb \
 && C=$([ "$TARGETARCH" = "arm64" ] && echo aarch64 || echo x86_64) \
 && curl -fsSL -o /tmp/awscli.zip "https://awscli.amazonaws.com/awscli-exe-linux-$C.zip" \
 && unzip -q /tmp/awscli.zip -d /tmp && /tmp/aws/install && rm -rf /tmp/aws /tmp/awscli.zip /var/lib/apt/lists/*
COPY requirements-controller.txt requirements.yml /opt/ctl/
RUN pip install --no-cache-dir --root-user-action=ignore -r /opt/ctl/requirements-controller.txt \
 && ansible-galaxy collection install -r /opt/ctl/requirements.yml -p /opt/ctl/collections
ENV ANSIBLE_COLLECTIONS_PATH=/opt/ctl/collections
WORKDIR /repo/infra/ansible
