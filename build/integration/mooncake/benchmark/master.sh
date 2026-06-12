#!/usr/bin/env bash

/opt/Mooncake/build/mooncake-store/src/mooncake_master   --root_fs_dir=/mnt/3fs   --enable_http_metadata_server=true   \
--http_metadata_server_host=0.0.0.0   --http_metadata_server_port=8055 