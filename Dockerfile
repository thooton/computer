FROM mcr.microsoft.com/devcontainers/base:ubuntu-24.04

ARG DEBIAN_FRONTEND=noninteractive

# Core CLI utilities + GUI / Electron / Chromium / Oak / Keyring runtime dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    dbus-x11 \
    desktop-file-utils \
    fonts-liberation \
    fonts-noto-color-emoji \
    gnome-keyring \
    gnupg \
    jq \
    libasound2t64 \
    libatk-bridge2.0-0t64 \
    libcups2t64 \
    libdrm2 \
    libegl1 \
    libgbm1 \
    libgl1 \
    libglib2.0-bin \
    libgtk-3-0t64 \
    libnotify4 \
    libnss3 \
    libsecret-1-0 \
    libsecret-tools \
    libxcomposite1 \
    libxdamage1 \
    libxkbcommon0 \
    libxrandr2 \
    libxshmfence1 \
    libxss1 \
    libxtst6 \
    python3 \
    ripgrep \
    tmux \
    unzip \
    wget \
    xdg-utils \
    xz-utils \
 && rm -rf /var/lib/apt/lists/*

# Install native Firefox (.deb) from Mozilla's official APT repo (avoids Ubuntu Snap stub)
RUN install -d -m 0755 /etc/apt/keyrings \
 && wget -q https://packages.mozilla.org/apt/repo-signing-key.gpg -O /etc/apt/keyrings/packages.mozilla.org.asc \
 && echo "deb [signed-by=/etc/apt/keyrings/packages.mozilla.org.asc] https://packages.mozilla.org/apt mozilla main" \
      > /etc/apt/sources.list.d/mozilla.list \
 && printf 'Package: *\nPin: origin packages.mozilla.org\nPin-Priority: 1000\n' \
      > /etc/apt/preferences.d/mozilla \
 && apt-get update \
 && apt-get install -y --no-install-recommends firefox \
 && rm -rf /var/lib/apt/lists/* \
 && update-alternatives --install /usr/bin/x-www-browser x-www-browser /usr/bin/firefox 200 \
 && update-alternatives --set x-www-browser /usr/bin/firefox

# Share an in-memory Secret Service between bootstrap and Antigravity launchers.
COPY --chmod=0755 scripts/with-antigravity-keyring /usr/local/bin/with-antigravity-keyring

# Install Google Antigravity Desktop App (Linux x64)
ARG ANTIGRAVITY_FALLBACK_URL="https://storage.googleapis.com/antigravity-public/antigravity-hub/2.37.0-6712985268387840/linux-x64/Antigravity.tar.gz"
RUN set -eu; \
    AGY_URL="$(curl -fsSL https://antigravity.google/docs/getting-started.md \
      | grep -oE 'https://storage\.googleapis\.com/[^)"]+linux-x64/Antigravity\.tar\.gz' \
      | head -n 1 || true)"; \
    if [ -z "${AGY_URL}" ]; then \
      AGY_URL="${ANTIGRAVITY_FALLBACK_URL}"; \
    fi; \
    echo "Installing Google Antigravity from ${AGY_URL}"; \
    mkdir -p /opt/antigravity; \
    curl -fsSL "${AGY_URL}" | tar -xzf - -C /opt/antigravity --strip-components=1; \
    printf '#!/usr/bin/env bash\nexport BROWSER="${BROWSER:-firefox}"\nexec /usr/local/bin/with-antigravity-keyring /opt/antigravity/antigravity --no-sandbox --disable-dev-shm-usage "$@"\n' \
      > /usr/local/bin/antigravity; \
    chmod +x /usr/local/bin/antigravity; \
    ICON_PATH="$(find /opt/antigravity -maxdepth 4 -iname '*icon*.png' -o -iname '*antigravity*.png' 2>/dev/null | head -n 1 || true)"; \
    printf '%s\n' \
      '[Desktop Entry]' \
      'Type=Application' \
      'Name=Google Antigravity' \
      'Comment=Google Antigravity Desktop App' \
      'Exec=/usr/local/bin/antigravity %U' \
      "Icon=${ICON_PATH:-applications-development}" \
      'Terminal=false' \
      'Categories=Development;IDE;' \
      'StartupWMClass=Antigravity' \
      > /usr/share/applications/antigravity.desktop

# Ensure ~/.local/bin is on PATH for login and non-login shells
ENV PATH="/home/vscode/.local/bin:${PATH}"
RUN printf 'export PATH="$HOME/.local/bin:$PATH"\n' > /etc/profile.d/local-bin.sh \
 && chmod 0644 /etc/profile.d/local-bin.sh

# Install Google Antigravity CLI (agy) and baseline latest oak_public as the vscode user
USER vscode
RUN curl -fsSL https://antigravity.google/cli/install.sh | bash

RUN set -eu; \
    OAK_DIR="$HOME/.local/share/oak"; \
    TMP_DIR="$(mktemp -d)"; \
    trap 'rm -rf "$TMP_DIR"' EXIT; \
    TAG="$(curl -fsSL https://api.github.com/repos/thooton/oak_public/releases/latest \
      | jq -r '.tag_name // empty' || true)"; \
    curl -fsSL "https://github.com/thooton/oak_public/releases/latest/download/oak-linux-x86_64.tar.gz" \
      -o "$TMP_DIR/oak-linux-x86_64.tar.gz"; \
    curl -fsSL "https://github.com/thooton/oak_public/releases/latest/download/oak-linux-x86_64.tar.gz.sha256" \
      -o "$TMP_DIR/oak-linux-x86_64.tar.gz.sha256"; \
    (cd "$TMP_DIR" && sha256sum -c oak-linux-x86_64.tar.gz.sha256); \
    rm -rf "$OAK_DIR"; \
    mkdir -p "$OAK_DIR"; \
    tar -xzf "$TMP_DIR/oak-linux-x86_64.tar.gz" -C "$OAK_DIR" --strip-components=1; \
    "$OAK_DIR/install.sh"; \
    [ -n "$TAG" ] && printf '%s\n' "$TAG" > "$OAK_DIR/.version" || true

USER root
