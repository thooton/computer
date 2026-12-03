FROM mcr.microsoft.com/devcontainers/base:ubuntu-24.04

LABEL org.opencontainers.image.source="https://github.com/thooton/computer" \
      org.opencontainers.image.description="Persistent Cloud Computer devcontainer (XFCE desktop over noVNC)"

ARG DEBIAN_FRONTEND=noninteractive

# Faster package installs: skip dpkg's per-file fsync (huge win for papirus/fonts/noto with
# 100k+ small files) and drop docs/man/help pages. This also applies to the desktop-lite
# feature, which is layered on top of this Dockerfile.
RUN printf 'force-unsafe-io\n' > /etc/dpkg/dpkg.cfg.d/02-unsafe-io \
 && printf '%s\n' \
      'path-exclude=/usr/share/doc/*' \
      'path-include=/usr/share/doc/*/copyright' \
      'path-exclude=/usr/share/man/*' \
      'path-exclude=/usr/share/groff/*' \
      'path-exclude=/usr/share/info/*' \
      'path-exclude=/usr/share/lintian/*' \
      'path-exclude=/usr/share/help/*' \
      'path-exclude=/usr/share/gnome/help/*' \
      'path-exclude=/usr/share/locale/*/LC_MESSAGES/*.mo' \
      > /etc/dpkg/dpkg.cfg.d/01-nodoc \
 && printf '%s\n' \
      'Acquire::Languages "none";' \
      'APT::Install-Recommends "false";' \
      'APT::Install-Suggests "false";' \
      > /etc/apt/apt.conf.d/99-fast-build

# Third-party APT repos (Mozilla for a native Firefox .deb instead of the Snap stub, GitHub CLI)
# are added first so everything installs in a single apt-get update + install.
RUN install -d -m 0755 /etc/apt/keyrings \
 && curl -fsSL https://packages.mozilla.org/apt/repo-signing-key.gpg -o /etc/apt/keyrings/packages.mozilla.org.asc \
 && echo "deb [signed-by=/etc/apt/keyrings/packages.mozilla.org.asc] https://packages.mozilla.org/apt mozilla main" \
      > /etc/apt/sources.list.d/mozilla.list \
 && printf 'Package: *\nPin: origin packages.mozilla.org\nPin-Priority: 1000\n' \
      > /etc/apt/preferences.d/mozilla \
 && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
      -o /etc/apt/keyrings/githubcli-archive-keyring.gpg \
 && chmod 0644 /etc/apt/keyrings/githubcli-archive-keyring.gpg \
 && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
      > /etc/apt/sources.list.d/github-cli.list

# Core CLI utilities + Modern XFCE4 desktop + GUI / Electron / Chromium / Oak (winit + wgpu) / Keyring runtime deps.
# The second group mirrors the desktop-lite feature's package list so that feature finds
# everything already installed and skips its own install pass.
RUN apt-get update && apt-get install -y --no-install-recommends \
    arc-theme \
    ca-certificates \
    curl \
    dbus-x11 \
    desktop-file-utils \
    fonts-inter \
    fonts-jetbrains-mono \
    fonts-liberation \
    fonts-noto-color-emoji \
    gnome-keyring \
    gnupg \
    gtk2-engines-murrine \
    jq \
    libasound2t64 \
    libatk-bridge2.0-0t64 \
    libcups2t64 \
    libdbus-1-3 \
    libdrm2 \
    libegl-mesa0 \
    libegl1 \
    libfontconfig1 \
    libgbm1 \
    libgl1 \
    libgl1-mesa-dri \
    libgles2 \
    libglib2.0-bin \
    libglx-mesa0 \
    libgtk-3-0t64 \
    libnotify4 \
    libnss3 \
    librsvg2-common \
    libsecret-1-0 \
    libsecret-tools \
    libvulkan1 \
    libx11-xcb1 \
    libxcb-randr0 \
    libxcomposite1 \
    libxcursor1 \
    libxdamage1 \
    libxi6 \
    libxkbcommon-x11-0 \
    libxkbcommon0 \
    libxrandr2 \
    libxshmfence1 \
    libxss1 \
    libxtst6 \
    mesa-vulkan-drivers \
    papirus-icon-theme \
    python3 \
    ripgrep \
    thunar \
    tmux \
    unzip \
    vulkan-tools \
    wget \
    xdg-desktop-portal-gtk \
    xdg-utils \
    xfce4-notifyd \
    xfce4-panel \
    xfce4-session \
    xfce4-settings \
    xfce4-terminal \
    xfce4-whiskermenu-plugin \
    xfdesktop4 \
    xfwm4 \
    xz-utils \
    firefox \
    gh \
    # --- desktop-lite feature packages (keep in sync with its install.sh) ---
    at-spi2-core \
    fbautostart \
    fluxbox \
    fonts-droid-fallback \
    fonts-noto \
    fonts-wqy-microhei \
    gnome-icon-theme \
    htop \
    libgbm-dev \
    libsecret-1-dev \
    libx11-dev \
    libxkbfile-dev \
    locales \
    mousepad \
    nano \
    nautilus \
    ncdu \
    python3-minimal \
    python3-numpy \
    seahorse \
    tigervnc-common \
    tigervnc-standalone-server \
    tigervnc-tools \
    tilix \
    x11-utils \
    x11-xserver-utils \
    xfonts-base \
    xfonts-terminus \
    xterm \
 && { update-alternatives --set x-session-manager /usr/bin/xfce4-session || true; } \
 && update-alternatives --install /usr/bin/x-www-browser x-www-browser /usr/bin/firefox 200 \
 && update-alternatives --set x-www-browser /usr/bin/firefox \
 && rm -rf /var/lib/apt/lists/*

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

# Ensure ~/.local/bin is on PATH and use 24-bit TrueColor VNC (required for Oak wgpu + crisp themes)
ENV PATH="/home/vscode/.local/bin:${PATH}" \
    VNC_RESOLUTION="1600x900x24"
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

# Repo files are copied after the slow download layers above, so editing them doesn't
# invalidate those layers when building with --cache-from.

# Share an in-memory Secret Service between bootstrap and Antigravity launchers.
COPY --chmod=0755 scripts/with-antigravity-keyring /usr/local/bin/with-antigravity-keyring

# Install workstation wallpaper and custom desktop application shortcuts
COPY assets/wallpaper.png /usr/share/backgrounds/workstation-wallpaper.png
COPY desktop/applications/ /usr/share/applications/

# Bake modern XFCE4 dark desktop configuration and TigerVNC xstartup into the image
COPY --chown=vscode:vscode --chmod=0755 desktop/xstartup /home/vscode/.vnc/xstartup
COPY --chown=vscode:vscode desktop/xfce4/ /home/vscode/.config/xfce4/
COPY --chown=vscode:vscode desktop/gtk-3.0/ /home/vscode/.config/gtk-3.0/

# Populate pinned taskbar launcher directories so icons work immediately on first boot
RUN set -eu; \
    PANEL_DIR="$HOME/.config/xfce4/panel"; \
    mkdir -p "$PANEL_DIR/launcher-3" "$PANEL_DIR/launcher-4" "$PANEL_DIR/launcher-5" \
             "$PANEL_DIR/launcher-6" "$PANEL_DIR/launcher-7"; \
    if [ -f /usr/share/applications/firefox.desktop ]; then \
        cp /usr/share/applications/firefox.desktop "$PANEL_DIR/launcher-3/firefox.desktop"; \
    else \
        printf '%s\n' '[Desktop Entry]' 'Type=Application' 'Name=Firefox' 'Exec=firefox %u' 'Icon=firefox' 'Terminal=false' \
            > "$PANEL_DIR/launcher-3/firefox.desktop"; \
    fi; \
    cp /usr/share/applications/antigravity.desktop "$PANEL_DIR/launcher-4/antigravity.desktop"; \
    cp "$HOME/.local/share/applications/oak.desktop" "$PANEL_DIR/launcher-5/oak.desktop"; \
    cp /usr/share/applications/workstation-terminal.desktop "$PANEL_DIR/launcher-6/workstation-terminal.desktop"; \
    if [ -f /usr/share/applications/thunar.desktop ]; then \
        cp /usr/share/applications/thunar.desktop "$PANEL_DIR/launcher-7/thunar.desktop"; \
    else \
        printf '%s\n' '[Desktop Entry]' 'Type=Application' 'Name=Files' 'Exec=thunar %F' 'Icon=system-file-manager' 'Terminal=false' \
            > "$PANEL_DIR/launcher-7/thunar.desktop"; \
    fi

USER root
RUN [ -f /home/vscode/.local/share/oak/oak.png ] && cp /home/vscode/.local/share/oak/oak.png /usr/share/pixmaps/oak.png || true \
 && update-desktop-database /usr/share/applications 2>/dev/null || true
