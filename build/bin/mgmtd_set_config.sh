#! /usr/bin/env bash

admin_cli -cfg /opt/3fs/conf/admin_cli.toml "init-cluster --mgmtd /opt/3fs/conf/mgmtd_main.toml 1 1048576 16"

