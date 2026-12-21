#!/usr/bin/env bash
# Run the full test suite (unit + integration) in a ZWebKitGTK runtime container
# against an uninstalled ZWebKitGTK build tree.
#
#   ZWEBKITGTK_BUILD=../zwebkitgtk/zwebkitgtk/build scripts/test-container.sh [unittest args]
#
# IMAGE must provide PyGObject, GTK 4, xvfb-run, bubblewrap, pypdf and WebKit's
# helper processes (files, not links) in /usr/local/libexec/webkitgtk-6.0
# (default: the fork's runtime dependency image). BUILD_DIR is the build directory
# inside the mount. WebKit's bubblewrap sandbox is on, which needs extra container
# privileges; WEBKIT_SANDBOX=0 runs without it.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGE="${IMAGE:-zwebkitgtk:deps-runtime}"
BUILD_HOST="${ZWEBKITGTK_BUILD:-$ROOT/../zwebkitgtk/zwebkitgtk/build}"
BUILD_DIR="${BUILD_DIR:-/build/build254}"

if [ "${WEBKIT_SANDBOX:-1}" = 1 ]; then
  SANDBOX_ARGS=(--security-opt seccomp=unconfined --security-opt apparmor=unconfined
                --cap-add SYS_ADMIN --cap-add NET_ADMIN)
else
  SANDBOX_ARGS=(-e WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS=1)
fi

if [ ! -d "$BUILD_HOST" ]; then
  echo "ZWebKitGTK build tree not found: $BUILD_HOST (set ZWEBKITGTK_BUILD)" >&2
  exit 1
fi

exec docker run --rm --init --name "${CONTAINER_NAME:-pyzwebkitgtk-test-$$}" "${SANDBOX_ARGS[@]}" \
  -v "$ROOT:/src:ro" -v "$BUILD_HOST:/build:ro" -w /src \
  -e GI_TYPELIB_PATH="$BUILD_DIR:/usr/lib/x86_64-linux-gnu/girepository-1.0" \
  -e LD_LIBRARY_PATH="$BUILD_DIR/lib" \
  -e WEBKIT_EXEC_PATH="$BUILD_DIR/bin" \
  -e WEBKIT_INJECTED_BUNDLE_PATH="$BUILD_DIR/lib" \
  -e WEBKIT_DISABLE_COMPOSITING_MODE=1 \
  -e WEBKIT_DISABLE_DMABUF_RENDERER=1 \
  -e LIBGL_ALWAYS_SOFTWARE=1 \
  -e GSK_RENDERER=cairo \
  -e GTK_A11Y=none \
  -e PYTHONPATH=/src/src \
  -e PYTHONDONTWRITEBYTECODE=1 \
  "$IMAGE" xvfb-run -a python3 -m unittest discover -s tests "$@"
