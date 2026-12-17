#!/bin/sh
set -eu

# 保留已挂载的证书。只在空卷首次启动时生成本机证书。
cd /etc/nginx/tls
if [ ! -e localhost.crt ] && [ ! -e localhost.key ]; then
    umask 077
    openssl req -x509 -newkey rsa:2048 -nodes -days 365 \
        -keyout localhost.key -out localhost.crt \
        -subj '/CN=localhost' -addext 'subjectAltName=DNS:localhost,IP:127.0.0.1'
fi
test -s localhost.key && test -s localhost.crt
