#!/bin/sh
set -eu

: "${SSH_PUBLIC_KEY:?SSH_PUBLIC_KEY is required}"
rm -f /etc/ssh/ssh_host_*
ssh-keygen -A
printf '%s\n' "$SSH_PUBLIC_KEY" > /root/.ssh/authorized_keys
chmod 700 /root/.ssh
chmod 600 /root/.ssh/authorized_keys

/usr/sbin/sshd -D -e >/tmp/sshd.log 2>&1 &
python3 -m http.server 8000 --bind 0.0.0.0 >/tmp/http.log 2>&1 &

tail -f /dev/null
