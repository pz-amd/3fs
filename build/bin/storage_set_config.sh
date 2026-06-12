#! /usr/bin/env bash

if [ -z "$1" ]; then
    echo "Must specify Mgmtd Service address, for example RDMA://192.168.10.1:28000"
    exit 1
fi


admin_cli -cfg /opt/3fs/conf/admin_cli.toml --config.mgmtd_client.mgmtd_server_addresses "'["$1"]'" "set-config --type STORAGE --file /opt/3fs/conf/storage_main.toml"
