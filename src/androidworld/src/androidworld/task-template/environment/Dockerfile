# Lightweight agent container (`main`). Connects to the isolated `emulator`
# sidecar over Compose networking (ADB server, non-secret RPC bridge, and CDP
# only; no emulator gRPC tunnel, AVD, KVM, private evaluation parameters, or
# scoring service live in this container).
FROM --platform=linux/amd64 python:3.11-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl unzip git procps ca-certificates socat ffmpeg build-essential \
    libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

ENV ANDROID_HOME=/opt/android
ENV ANDROID_SDK_ROOT=/opt/android
ENV PATH="$PATH:${ANDROID_HOME}/platform-tools"
RUN mkdir -p "${ANDROID_HOME}" \
    && curl -fsSL https://dl.google.com/android/repository/platform-tools_r35.0.2-linux.zip -o /tmp/platform-tools.zip \
    && unzip -q /tmp/platform-tools.zip -d "${ANDROID_HOME}" \
    && rm -f /tmp/platform-tools.zip

ENV GRPC_VERBOSITY=ERROR GRPC_ENABLE_FORK_SUPPORT=0 GLOG_minloglevel=2

# AndroidWorld (pinned commit; provides client libraries for the agent environment).
RUN git clone https://github.com/google-research/android_world.git /opt/android_world \
    && cd /opt/android_world && git checkout 55ddaf5edc6f6c25673aed343907d5b9dca66f84 \
    && pip install --no-cache-dir . Pillow==10.4.0 websocket-client==1.8.0 \
    && python3 -c "import cv2; from android_world import registry; from android_world.agents import t3a"

COPY agent_entrypoint.sh wait_for_emulator.sh /opt/aw/
COPY task_meta.json /opt/aw/task_meta.json
RUN chmod +x /opt/aw/*.sh && mkdir -p /workspace /logs
WORKDIR /workspace
ENTRYPOINT ["/opt/aw/agent_entrypoint.sh"]
CMD ["sleep", "infinity"]
