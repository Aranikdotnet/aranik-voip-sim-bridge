FROM ubuntu:26.04@sha256:0e73b71479e7bc5f006bca872e25c3cd680dc052a0116f90d63ae363537db0dd
ENV DEBIAN_FRONTEND=noninteractive
RUN printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d \
 && chmod 755 /usr/sbin/policy-rc.d \
 && apt-get update \
 && apt-get install -y --no-install-recommends asterisk \
 && rm -rf /var/lib/apt/lists/* \
 && usermod -u 10001 asterisk \
 && groupmod -g 10001 asterisk \
 && install -d -o 10001 -g 10001 /run/asterisk /var/log/asterisk /var/spool/asterisk \
 && chown -R 10001:10001 /var/lib/asterisk /var/spool/asterisk /var/log/asterisk
USER 10001:10001
ENTRYPOINT ["/usr/sbin/asterisk", "-f", "-vvv", "-C", "/etc/asterisk/asterisk.conf"]
