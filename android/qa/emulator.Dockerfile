# Test-only (android/qa): an Android 14 emulator on top of the build toolchain.
# Needs KVM. Never part of the shipped app.
FROM troubadour-android-build:1
# The emulator needs these system libraries even when run headless
# (measured with ldd over the emulator and its bundled libraries).
RUN apt-get update && apt-get install -y --no-install-recommends \
      libbsd0 libdbus-1-3 libdrm2 libice6 libnss3 libpulse0 libsm6 \
      libx11-6 libxcb1 libxext6 libxi6 libxkbfile1 \
 && rm -rf /var/lib/apt/lists/*
RUN "$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager" "emulator" \
      "system-images;android-34;google_apis;x86_64" > /dev/null \
 && echo no | "$ANDROID_HOME/cmdline-tools/latest/bin/avdmanager" create avd \
      -n t -k "system-images;android-34;google_apis;x86_64" -d pixel_6 > /dev/null \
 && chmod -R a+rwX /root /opt/android-sdk
ENV PATH="${PATH}:/opt/android-sdk/emulator:/opt/android-sdk/platform-tools"
