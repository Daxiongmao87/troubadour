# The Android build toolchain, pinned and checksummed. Everything comes from
# Docker Hub (the JDK image), dl.google.com (the SDK) and services.gradle.org
# (Gradle); the Gradle build itself then reads Google's and Maven Central's
# repositories. Nothing here depends on GitHub.
#
# The build runs as the invoking user, not root: the SDK is installed whole
# (platform-tools included, so the Gradle plugin never tries to add to it)
# and made readable and runnable by everyone.
#
# Building this image accepts the Android SDK licenses on behalf of whoever
# runs scripts/build_android.sh (README.md says so).
FROM eclipse-temurin:17-jdk-jammy

ARG CMDLINE=commandlinetools-linux-16111833_latest.zip
ARG CMDLINE_SHA1=e025545c62a8e64c7559119566a569fb1dec5f60
ARG GRADLE=8.7
ARG GRADLE_SHA256=544c35d6bd849ae8a5ed0bcea39ba677dc40f49df7d1835561582da2009b961d

ENV ANDROID_HOME=/opt/android-sdk
RUN apt-get update \
 && apt-get install -y --no-install-recommends unzip curl \
 && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL -o /tmp/cmdline.zip "https://dl.google.com/android/repository/${CMDLINE}" \
 && echo "${CMDLINE_SHA1}  /tmp/cmdline.zip" | sha1sum -c - \
 && mkdir -p "$ANDROID_HOME/cmdline-tools" \
 && unzip -q /tmp/cmdline.zip -d "$ANDROID_HOME/cmdline-tools" \
 && mv "$ANDROID_HOME/cmdline-tools/cmdline-tools" "$ANDROID_HOME/cmdline-tools/latest" \
 && rm /tmp/cmdline.zip
RUN yes | "$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager" --licenses > /dev/null \
 && "$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager" \
      "platforms;android-34" "build-tools;34.0.0" "platform-tools" > /dev/null \
 && chmod -R a+rX "$ANDROID_HOME"
RUN curl -fsSL -o /tmp/gradle.zip "https://services.gradle.org/distributions/gradle-${GRADLE}-bin.zip" \
 && echo "${GRADLE_SHA256}  /tmp/gradle.zip" | sha256sum -c - \
 && unzip -q /tmp/gradle.zip -d /opt \
 && ln -s "/opt/gradle-${GRADLE}/bin/gradle" /usr/local/bin/gradle \
 && rm /tmp/gradle.zip
ENV PATH="${PATH}:${ANDROID_HOME}/build-tools/34.0.0"
