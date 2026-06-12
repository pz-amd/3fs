#! /usr/bin/env bash

admin_cli -cfg /opt/3fs/conf/admin_cli.toml "set-config --type FUSE --file /opt/3fs/conf/hf3fs_fuse_main.toml"
