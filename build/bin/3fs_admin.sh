#! /usr/bin/env bash

admin_cli -cfg /opt/3fs/conf/admin_cli.toml --config.user_info.token "$(< /opt/3fs/conf/token.txt)"   "$@"
