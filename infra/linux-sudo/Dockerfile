# infra/linux-sudo/Dockerfile
#
# Debian-based image that ships `sudo` pre-configured for a non-root `agent`
# operator. Use this when a container needs bounded privilege escalation
# (e.g. a self-hosted runner, or an agent worker that restarts services or
# installs packages at runtime).
#
# The sudoers drop-in is validated at build time with `visudo -c`, so a broken
# config fails the build instead of shipping.
#
# Build:  docker build -f infra/linux-sudo/Dockerfile -t ai2027-linux-sudo .
# Run:    docker run --rm -it ai2027-linux-sudo sudo -l
FROM debian:12-slim

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
 && apt-get install -y --no-install-recommends sudo ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# Create the operator account (Debian already provides the `sudo` group).
RUN useradd --create-home --uid 10001 agent

# Managed sudoers drop-in (passwordless for automation; flip to require a
# password for hardened environments).
COPY sudoers.d/ai2027-operator /etc/sudoers.d/ai2027-operator
RUN chmod 0440 /etc/sudoers.d/ai2027-operator \
 && mkdir -p /var/log && touch /var/log/sudo.log \
 && visudo -c -f /etc/sudoers.d/ai2027-operator

USER agent
WORKDIR /home/agent

CMD ["sudo", "-l"]
