#!/usr/bin/env bash
# Run INSIDE the build container: install the ZWebKitGTK helper processes and
# injected bundle where the (uninstalled) 6.0 library looks for them, plus the
# runtime/test tooling used around the bindings.
set -euo pipefail
B="${BUILD_DIR:-/build/build254}"

mkdir -p /usr/local/libexec/webkitgtk-6.0
cp "$B"/bin/WebKitNetworkProcess "$B"/bin/WebKitWebProcess /usr/local/libexec/webkitgtk-6.0/ 2>/dev/null || true
cp "$B"/bin/WebKitGPUProcess /usr/local/libexec/webkitgtk-6.0/ 2>/dev/null || true

mkdir -p /usr/local/lib/webkitgtk-6.0/injected-bundle
cp "$B"/lib/libwebkitgtkinjectedbundle.so /usr/local/lib/webkitgtk-6.0/injected-bundle/ 2>/dev/null || true

apt-get update -qq >/dev/null 2>&1 || true
apt-get install -y -qq poppler-utils dbus-x11 libgl1-mesa-dri xvfb \
    python3-pip python3-gi gir1.2-gtk-4.0 ghostscript default-jre-headless \
    bubblewrap unzip fonts-dejavu-core >/dev/null 2>&1 || true
pip install --quiet --break-system-packages "pypdf<8" reportlab >/dev/null 2>&1 \
    || apt-get install -y -qq python3-pypdf python3-reportlab >/dev/null 2>&1 || true
echo "runtime helpers installed under /usr/local/lib{exec,}/webkitgtk-6.0"
