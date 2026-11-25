FROM alpine:3.20

RUN apk add --no-cache openssh python3 docker-cli \
    && mkdir -p /root/.ssh /run/sshd

COPY entrypoint.sh /usr/local/bin/inventory-entrypoint
RUN chmod +x /usr/local/bin/inventory-entrypoint

EXPOSE 22 8000
ENTRYPOINT ["/usr/local/bin/inventory-entrypoint"]
