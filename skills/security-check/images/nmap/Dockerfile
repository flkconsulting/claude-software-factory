# Port scan image for the security check (module web, `## Deep`).
# Built locally on each machine and never pushed to a registry: nmap is under the
# Nmap Public Source License (NPSL); internal use is free, redistributing an image
# that contains nmap is not. Base image pinned by digest, nmap by package version.
FROM docker.io/library/alpine:3.23@sha256:469c9ea410b9215eaee7976ba6c0639039b444be8e5d638f7abbada189971eb2

RUN apk add --no-cache nmap=7.97-r0 \
 && adduser -D -u 10001 scan

# Connect scans (-sT) need no root rights.
USER scan
ENTRYPOINT ["nmap"]
