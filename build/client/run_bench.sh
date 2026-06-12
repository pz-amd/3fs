#!/usr/bin/env bash

/opt/3fs/bin/storage_bench   --clusterMode   --clientConfig=/opt/3fs/conf/admin_cli.toml   --mgmtdEndpoints="RDMA://192.168.50.1:28000"   \
--clusterId=tas300   --ibvDevices="bnxt_re3"   --ibnetZones="tas300:192.168.50.0/28"   --numCoroutines=32   \
--numReadSecs=120   --statsFilePath=./perfstats.csv --chainTableId=1 --readBatchSize=2 --readSize=524288