# What ./tgemu setup asks for on Ubuntu, and nothing else: the README's own line.
FROM ubuntu:24.04
RUN apt-get update && apt-get install -y --no-install-recommends python3 ca-certificates git gcc make patch xz-utils libc6-dev libjpeg-dev clang lld llvm binutils bash busybox iproute2 util-linux dnsmasq-base curl sudo && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --shell /bin/bash flyer && echo "flyer ALL=(ALL) NOPASSWD: ALL" > /etc/sudoers.d/flyer
# For the tests that look at pages: what ./tgemu setup browser asks for.
RUN apt-get update && apt-get install -y --no-install-recommends libnss3 libgbm1 libasound2t64 libatk-bridge2.0-0t64 libxkbcommon0 libxcomposite1 libxdamage1 libxrandr2 libxfixes3 fontconfig fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
USER flyer
