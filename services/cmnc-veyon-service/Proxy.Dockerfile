FROM ubuntu:noble-20261214 AS input-builder
ENV DEBIAN_FRONTEND=noninteractive
RUN --mount=type=bind,source=services/cmnc-veyon-service/apt-install.sh,target=/tmp/apt-install.sh \
    --mount=type=cache,id=cmnc-veyon-noble-apt,target=/var/cache/cmnc-apt,sharing=locked \
    sh /tmp/apt-install.sh \
    ca-certificates build-essential cmake ninja-build python3 qt6-base-dev \
    qt6-5compat-dev qt6-httpserver-dev qt6-websockets-dev qt6-base-private-dev \
    qt6-websockets-private-dev libqca-qt6-dev libssl-dev libvncserver-dev \
    && rm -rf /var/lib/apt/lists/*
ADD --checksum=sha256:99bfa4eeeb824e4951e43e9f2ceed7cee355f45b2c3805857ad03427c3a3f797 https://codeload.github.com/veyon/veyon/tar.gz/refs/tags/v4.11.7 /tmp/veyon-source.tar.gz
# GitHub source archives omit submodules. Use the same LibVNCServer revision as the release.
ADD --checksum=sha256:447570373c68b01ce006c7da4c07e9d6e8f07a08ccb3b3e8a367a51a234ba359 https://codeload.github.com/veyon/libvncserver/tar.gz/1fe8f80928c472e8dec30ce5a10ef2d0688e65aa /tmp/libvncserver-source.tar.gz
RUN mkdir /source && tar -xzf /tmp/veyon-source.tar.gz -C /source --strip-components=1 \
    && mkdir -p /source/3rdparty/libvncserver \
    && tar -xzf /tmp/libvncserver-source.tar.gz -C /source/3rdparty/libvncserver --strip-components=1
COPY services/cmnc-veyon-service/native-input /patch
RUN python3 /patch/patch.py /source \
    && cmake -S /source -B /build -G Ninja -DWITH_CORE_ONLY=ON -DWITH_BUNDLED_LIBVNC=ON -DWITH_TRANSLATIONS=OFF -DWITH_LTO=OFF -DWITH_PCH=OFF -DCMAKE_BUILD_TYPE=Release \
    && cmake --build /build --target webapi --parallel 2


FROM input-builder AS qt-http-builder
ADD --checksum=sha256:0e160bfcbb2573c5be27d97538a646decfd2e7eb2b465da73d80de9bc3c6ca53 https://codeload.github.com/qt/qthttpserver/tar.gz/refs/tags/v6.4.2 /tmp/qt-http-source.tar.gz
RUN mkdir /qt-http-source && tar -xzf /tmp/qt-http-source.tar.gz -C /qt-http-source --strip-components=1
COPY services/cmnc-veyon-service/qt-http-fix /qt-http-fix
RUN python3 /qt-http-fix/patch.py /qt-http-source \
    && cmake -S /qt-http-source -B /qt-http-build -G Ninja -DCMAKE_BUILD_TYPE=Release -DQT_BUILD_TESTS=OFF -DQT_BUILD_EXAMPLES=OFF \
    && cmake --build /qt-http-build --parallel 2

FROM ubuntu:noble-20261214

ENV DEBIAN_FRONTEND=noninteractive QT_QPA_PLATFORM=offscreen XDG_RUNTIME_DIR=/tmp/veyon-runtime VEYON_LOG_LEVEL=warning
ADD --checksum=sha256:7b72d72c9fb56acc57275f0a47fcb59c14b605f12eedff88abc4079712e0ed81 https://github.com/veyon/veyon/releases/download/v4.11.7/veyon_4.11.7.0-ubuntu.24.04_amd64.deb /tmp/veyon.deb
RUN --mount=type=bind,source=services/cmnc-veyon-service/apt-install.sh,target=/tmp/apt-install.sh \
    --mount=type=cache,id=cmnc-veyon-noble-apt,target=/var/cache/cmnc-apt,sharing=locked \
    sh /tmp/apt-install.sh /tmp/veyon.deb curl libqca-qt6-plugins qt6-qpa-plugins \
    && rm -f /tmp/veyon.deb \
    && rm -rf /var/lib/apt/lists/*
RUN veyon-cli config set Master/ComputerMonitoringImageQuality 0 \
    && veyon-cli config set Master/ComputerMonitoringUpdateInterval 33 \
    && veyon-cli config set Demo/SlowDownThumbnailUpdates false \
    && veyon-cli config set WebAPI/ConnectionLimit 128 \
    && veyon-cli config set WebAPI/ConnectionIdleTimeout 60 \
    && veyon-cli config set Logging/LogFileDirectory /tmp/veyon-logs \
    && veyon-cli config set Logging/LogToStdErr true \
    && veyon-cli config set Logging/LogFileSizeLimitEnabled true \
    && veyon-cli config set Logging/LogFileSizeLimit 10 \
    && veyon-cli config set Logging/LogFileRotationEnabled true \
    && veyon-cli config set Logging/LogFileRotationCount 2 \
    && useradd --uid 10001 --create-home veyon \
    && mkdir -p /tmp/veyon-runtime /tmp/veyon-logs \
    && chown -R 10001:10001 /tmp/veyon-runtime /tmp/veyon-logs \
    && chmod 700 /tmp/veyon-runtime /tmp/veyon-logs
COPY --from=input-builder /build/plugins/webapi/webapi.so /usr/lib/x86_64-linux-gnu/veyon/webapi.so
COPY --from=qt-http-builder /qt-http-build/lib/x86_64-linux-gnu/libQt6HttpServer.so.6.4.2 /usr/lib/x86_64-linux-gnu/libQt6HttpServer.so.6.4.2
USER 10001:10001
CMD ["veyon-cli", "webapi", "runserver"]
